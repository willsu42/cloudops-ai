"""The Bedrock smoke test, run offline.

The real adapters are used with the same fakes as test_bedrock.py: botocore's
Stubber for Titan and a mock HTTP transport around the Anthropic SDK client.
No AWS call is made.
"""

from __future__ import annotations

import io
import json
import math
from typing import Any

import anthropic
import boto3
import httpx2
import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber

from app import smoke_bedrock
from app.core.config import REPO_ROOT
from app.providers.bedrock import DEFAULT_LLM_MODEL, BedrockEmbeddingProvider, BedrockLLMProvider
from app.smoke_bedrock import CheckResult, load_inputs, run_smoke

EVIDENCE, ANSWER, ABSTAIN = load_inputs(REPO_ROOT / "datasets")
UNIT = [1.0 / math.sqrt(1024)] * 1024


def _draft(abstained: bool, claims: list[tuple[str, list[str]]]) -> str:
    return json.dumps(
        {
            "abstained": abstained,
            "summary": "" if abstained else "Quote calculates shipping costs.",
            "claims": [{"text": t, "citations": c} for t, c in claims],
            "limitations": ["Only the supplied passages were used."],
        }
    )


GOOD = _draft(False, [("The quote service calculates shipping costs.", ["S1"])])
ABSTAINED = _draft(True, [])


def _embedder(payloads: list[object]) -> tuple[BedrockEmbeddingProvider, Stubber]:
    client = boto3.client(
        "bedrock-runtime",
        region_name="us-east-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )
    stub = Stubber(client)
    for payload in payloads:
        data = json.dumps(payload).encode()
        body = StreamingBody(io.BytesIO(data), len(data))
        stub.add_response("invoke_model", {"body": body, "contentType": "application/json"})
    stub.activate()
    return BedrockEmbeddingProvider(client), stub


def _message(text: str) -> dict[str, object]:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": DEFAULT_LLM_MODEL,
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 10},
    }


def _llm(responses: list[httpx2.Response]) -> BedrockLLMProvider:
    queue = list(responses)
    client = anthropic.AsyncAnthropicBedrockMantle(
        skip_auth=True,
        aws_region="us-east-1",
        max_retries=0,
        http_client=httpx2.AsyncClient(
            transport=httpx2.MockTransport(lambda request: queue.pop(0))
        ),
    )
    return BedrockLLMProvider(client)


def ok(text: str) -> httpx2.Response:
    return httpx2.Response(200, json=_message(text))


async def _run(vector: object, drafts: list[httpx2.Response]) -> dict[str, CheckResult]:
    embedder, stub = _embedder([{"embedding": vector}])
    results = await run_smoke(embedder, _llm(drafts), EVIDENCE, ANSWER, ABSTAIN)
    stub.assert_no_pending_responses()
    return {r.name: r for r in results}


def test_inputs_are_real_passages() -> None:
    assert 1 <= len(EVIDENCE) <= smoke_bedrock.MAX_PASSAGES
    assert [e.label for e in EVIDENCE] == [f"S{i}" for i in range(1, len(EVIDENCE) + 1)]
    assert ANSWER.should_abstain is False and ABSTAIN.should_abstain is True


async def test_all_checks_pass() -> None:
    results = await _run(UNIT, [ok(GOOD), ok(ABSTAINED)])
    assert all(r.passed for r in results.values())
    assert any("claim [S1]" in line for line in results["answer"].details)
    assert "abstained: True" in results["abstain"].details


async def test_abstaining_on_the_answerable_case_is_only_a_warning() -> None:
    results = await _run(UNIT, [ok(ABSTAINED), ok(ABSTAINED)])
    assert results["answer"].passed
    assert any(line.startswith("warning:") for line in results["answer"].details)


@pytest.mark.parametrize(
    ("vector", "problem"),
    [
        ([0.5] * 4, "dimension 4"),
        ([0.0] * 1024, "norm 0.0000"),
    ],
)
async def test_bad_vectors_fail_the_embed_check(vector: list[float], problem: str) -> None:
    results = await _run(vector, [ok(GOOD), ok(ABSTAINED)])
    assert not results["embed"].passed
    assert any(problem in line for line in results["embed"].details)


async def test_unknown_label_fails() -> None:
    bad = _draft(False, [("Quote calculates costs.", ["S1", "S9"])])
    results = await _run(UNIT, [ok(bad), ok(ABSTAINED)])
    assert not results["answer"].passed
    assert "1 citation(s) to unknown labels" in results["answer"].details


async def test_uncited_claim_fails() -> None:
    bad = _draft(False, [("Quote calculates costs.", ["S1"]), ("Uncited.", [])])
    results = await _run(UNIT, [ok(bad), ok(ABSTAINED)])
    assert not results["answer"].passed
    assert "1 claim(s) dropped for missing citations" in results["answer"].details


async def test_malformed_drafts_fail_after_the_retry() -> None:
    results = await _run(UNIT, [ok("not json"), ok("still not json"), ok(ABSTAINED)])
    assert not results["answer"].passed
    assert "draft did not parse as the required JSON" in results["answer"].details
    assert results["abstain"].passed


async def test_refuses_without_a_region(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("AWS_REGION", raising=False)

    def fail(**_: Any) -> None:
        raise AssertionError("providers must not be built without a region")

    monkeypatch.setattr("app.providers.bedrock.create_bedrock_providers", fail)
    assert await smoke_bedrock._main([]) == 2
    assert "refused" in capsys.readouterr().out


async def test_provider_error_prints_only_the_sanitized_message(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    embedder, _ = _embedder([{"embedding": UNIT}])
    llm = _llm([httpx2.Response(403, json={"message": "secret detail"})])
    monkeypatch.setattr(
        "app.providers.bedrock.create_bedrock_providers", lambda **_: (embedder, llm)
    )
    assert await smoke_bedrock._main(["--region", "us-east-1"]) == 1
    out = capsys.readouterr().out
    assert "FAIL  bedrock generation failed: HTTP 403" in out
    assert "model access" in out
    assert "secret detail" not in out
