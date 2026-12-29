from contextvars import ContextVar, Token

# Har request ka ID yahan rehta hai. Logs, error responses aur audit rows
# isi se ID uthate hain. Request khatam hone par middleware ise reset karta hai.
_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)


def get_request_id() -> str | None:
    return _request_id.get()


def set_request_id(value: str) -> Token[str | None]:
    return _request_id.set(value)


def reset_request_id(token: Token[str | None]) -> None:
    _request_id.reset(token)
