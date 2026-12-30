"""Tests ke liye nakli provider: koi network nahi, jawab pehle se tay."""

from collections.abc import Iterable

from app.brain.llm.base import LlmError, LlmRequest, LlmResult


class FakeProvider:
    """`script` ke jawab ek ek karke deta hai; LlmError item ho to wahi uthata hai."""

    name = "fake"

    def __init__(
        self, script: Iterable[str | LlmError] = (), model: str = "fake-model"
    ) -> None:
        self._script = list(script)
        self.model = model
        self.requests: list[LlmRequest] = []

    def complete(self, request: LlmRequest) -> LlmResult:
        self.requests.append(request)
        if not self._script:
            return LlmResult(content="{}", model=self.model)
        item = self._script.pop(0)
        if isinstance(item, LlmError):
            raise item
        return LlmResult(content=item, model=self.model)
