import json
from datetime import date, datetime
from enum import Enum
from io import StringIO
from uuid import UUID

import pytest

from pyail import PyAILInvalidFormat
from pyail.core import dump_json_value, write_json


def test_export_serializes_nested_values(tmp_path):
    class Category(Enum):
        SCAM = 'scam'

    path = tmp_path / 'metadata.json'
    identifier = UUID(int=1)
    write_json(path, {'ids': {identifier}, 'categories': frozenset([Category.SCAM]),
                      'dates': [date(2026, 1, 2), datetime(2026, 1, 2, 12, 30)]})
    assert json.loads(path.read_text(encoding='utf-8')) == {
        'ids': [str(identifier)], 'categories': ['scam'],
        'dates': ['2026-01-02', '2026-01-02T12:30:00'],
    }


def test_export_rejects_unsupported_set_members():
    with pytest.raises(PyAILInvalidFormat, match='object'):
        dump_json_value(StringIO(), {object()})
