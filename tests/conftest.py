from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest


class FakeMessages:
    """Stands in for ``anthropic.Anthropic().messages``: replays scripted tool inputs."""

    def __init__(self, inputs: list[dict[str, Any] | None]):
        self.inputs = list(inputs)
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        payload = self.inputs.pop(0)
        n = len(self.calls)
        content = (
            [SimpleNamespace(type="text", text="I could not find an invoice.")]
            if payload is None
            else [
                SimpleNamespace(
                    type="tool_use", id=f"toolu_{n}", name="record_invoice", input=payload
                )
            ]
        )
        return SimpleNamespace(
            content=content, usage=SimpleNamespace(input_tokens=100, output_tokens=50)
        )


class FakeClient:
    def __init__(self, inputs: list[dict[str, Any] | None]):
        self.messages = FakeMessages(inputs)


@pytest.fixture
def fake_client():
    return FakeClient
