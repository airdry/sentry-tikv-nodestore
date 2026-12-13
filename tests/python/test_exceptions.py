import pytest

from sentry_tikv_nodestore import (
    RawClient,
    TiKVConnectionError,
    TiKVError,
    TiKVServerError,
    TiKVTimeoutError,
)


@pytest.mark.parametrize(
    "error_type", [TiKVTimeoutError, TiKVConnectionError, TiKVServerError]
)
def test_specific_errors_subclass_tikv_error(error_type: type[Exception]) -> None:
    assert issubclass(error_type, TiKVError)


def test_tikv_error_is_an_exception() -> None:
    assert issubclass(TiKVError, Exception)


def test_errors_carry_their_message() -> None:
    with pytest.raises(TiKVError, match="boom"):
        raise TiKVTimeoutError("boom")


def test_public_api_exports_client_and_errors() -> None:
    assert callable(RawClient.connect)
    assert issubclass(TiKVError, Exception)
