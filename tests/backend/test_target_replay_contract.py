from uuid import NAMESPACE_URL, uuid5

import pytest
from pydantic import TypeAdapter, ValidationError

from sentinel.models import DemoInput, RagInput, ReplayInput
from sentinel.replay.target import TargetAdapterBridge, answer_hash
from sentinel.store import Conflict


def test_catalog_reference_and_arithmetic_contract():
    schema = TypeAdapter(ReplayInput)
    fixture_id = str(uuid5(NAMESPACE_URL, "synthetic-test"))
    reference = {"task": "rag", "corpus_version": "sentinel-synthetic-v1", "fixture_id": fixture_id}
    assert isinstance(schema.validate_python(reference), RagInput)
    assert isinstance(schema.validate_python({"task": "add", "left": 1, "right": 2}), DemoInput)
    for extra in ({"prompt": "raw"}, {"recorded_tool_outputs": []}, {"question": "raw"}):
        with pytest.raises(ValidationError):
            schema.validate_python(reference | extra)
    with pytest.raises(ValidationError):
        schema.validate_python(reference | {"corpus_version": "unknown"})


def test_catalog_rejects_unknown_and_missing_recorded_outputs():
    bridge = TargetAdapterBridge.__new__(TargetAdapterBridge)
    reference = RagInput(task="rag", corpus_version="sentinel-synthetic-v1",
                         fixture_id=str(uuid5(NAMESPACE_URL, "synthetic-test")))
    bridge.catalog = {}
    with pytest.raises(Conflict, match="unknown_replay_fixture"):
        bridge.fixture(reference)
    bridge.catalog[reference.fixture_id] = {
        "sanitized_input": {"corpus_version": reference.corpus_version, "question": "Example?"},
        "recorded_tool_outputs": [],
    }
    with pytest.raises(Conflict, match="invalid_replay_fixture"):
        bridge.fixture(reference)
    assert answer_hash("  SAMPLE answer ") == answer_hash("sample answer")
