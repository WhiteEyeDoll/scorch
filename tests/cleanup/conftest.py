import pytest


@pytest.fixture(params=["delete_or_redact", "redact"])
def redacting_action(request):
    """A message action that redacts, with or without deleting first."""
    return request.param
