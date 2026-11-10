"""Domain errors."""


class AlreadyProcessing(Exception):
    """Another request holds the claim on this idempotency key and has not finished."""

    def __init__(self, idempotency_key: str) -> None:
        super().__init__(f"message {idempotency_key!r} is already being processed")
        self.idempotency_key = idempotency_key
