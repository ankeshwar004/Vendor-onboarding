from hashlib import sha256
from typing import TypedDict
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.encrypted import EncryptedSerializer
from langgraph.graph import END, START, StateGraph

from src.models.state import WorkflowSubmission
from src.services.storage import (
    DocumentStorageError, LocalDocumentStorage, document_object_key,
)


def test_local_storage_is_immutable_idempotent_and_hash_checked(tmp_path):
    storage = LocalDocumentStorage(tmp_path / "documents")
    data = b"%PDF-1.4 synthetic durable document"
    digest = sha256(data).hexdigest()
    key = document_object_key(str(uuid4()), str(uuid4()), 2, digest)

    assert storage.put(key, data, digest) == key
    assert storage.put(key, data, digest) == key
    assert storage.get(key, digest) == data
    assert "/v2/" in key

    with pytest.raises(DocumentStorageError, match="STORAGE_HASH_MISMATCH"):
        storage.put(key, data + b"changed", digest)
    with pytest.raises(DocumentStorageError, match="STORAGE_KEY_INVALID"):
        storage.get("../outside.pdf", digest)


def test_workflow_submission_assigns_stable_persistent_ids():
    submission = WorkflowSubmission()
    copied = submission.model_copy()
    assert copied.application_id == submission.application_id
    assert copied.thread_id == submission.thread_id
    assert copied.run_id == submission.run_id
    assert copied.submission_id == submission.submission_id
    assert len({submission.application_id, submission.thread_id, submission.run_id,
                submission.submission_id}) == 4


class CounterState(TypedDict):
    count: int
    private_value: str


def _counter_graph(checkpointer):
    builder = StateGraph(CounterState)
    builder.add_node("increment", lambda state: {"count": state["count"] + 1})
    builder.add_edge(START, "increment")
    builder.add_edge("increment", END)
    return builder.compile(checkpointer=checkpointer)


def test_encrypted_checkpoint_survives_graph_reconstruction_without_plaintext():
    serde = EncryptedSerializer.from_pycryptodome_aes(key=b"0123456789abcdef0123456789abcdef")
    saver = InMemorySaver(serde=serde)
    config = {"configurable": {"thread_id": str(uuid4())}}
    secret = "synthetic-private-account-value"

    first_graph = _counter_graph(saver)
    result = first_graph.invoke({"count": 0, "private_value": secret}, config=config)
    assert result["count"] == 1

    reconstructed_graph = _counter_graph(saver)
    recovered = reconstructed_graph.get_state(config)
    assert recovered.values == {"count": 1, "private_value": secret}

    serialized = serde.dumps_typed({"private_value": secret})
    assert "+aes" in serialized[0]
    assert secret.encode() not in serialized[1]
