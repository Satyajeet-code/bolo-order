import pytest

from services.health_service import HealthService


class FakeHealthRepository:
    """Stands in for HealthRepository: no database needed to test the service's decisions."""

    def __init__(self, *, trgm: bool = True, fail: bool = False):
        self._trgm = trgm
        self._fail = fail

    async def ping(self) -> bool:
        if self._fail:
            raise ConnectionError("database is down")
        return True

    async def server_version(self) -> str:
        return "16.4"

    async def extension_installed(self, name: str) -> bool:
        assert name == "pg_trgm"
        return self._trgm


def make_service(repo: FakeHealthRepository) -> HealthService:
    service = HealthService(request_id="test-request", conn=None)  # type: ignore[arg-type]
    service.health_repo = repo  # type: ignore[assignment]
    return service


async def test_ok_when_the_database_answers_and_pg_trgm_is_installed():
    result = await make_service(FakeHealthRepository()).check()
    assert (result.status, result.database, result.pg_trgm) == ("ok", "connected", True)
    assert result.server_version == "16.4"


async def test_degraded_when_pg_trgm_is_missing():
    result = await make_service(FakeHealthRepository(trgm=False)).check()
    assert (result.status, result.database, result.pg_trgm) == ("degraded", "connected", False)


async def test_error_when_the_database_does_not_answer():
    result = await make_service(FakeHealthRepository(fail=True)).check()
    assert (result.status, result.database, result.pg_trgm) == ("error", "disconnected", False)
    assert result.server_version is None


@pytest.mark.parametrize("name", ["pg_trgm"])
def test_base_repository_rejects_a_table_name_that_is_not_an_identifier(name):
    from repository.base_repository import BaseRepository

    class BadRepository(BaseRepository):
        table = "orders; DROP TABLE orders"

    with pytest.raises(ValueError):
        BadRepository(request_id="r", conn=None)._table()  # type: ignore[arg-type]

    class GoodRepository(BaseRepository):
        table = name

    assert GoodRepository(request_id="r", conn=None)._table() == name  # type: ignore[arg-type]
