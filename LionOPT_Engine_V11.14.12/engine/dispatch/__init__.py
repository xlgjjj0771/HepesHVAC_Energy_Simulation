"""State, control strategies, and optimization."""


def normalize_optimizer(value: str) -> str:
    """Use the current optimizer name for requests saved before the rename."""
    return "lionOPT" if value == "twincool" else value
