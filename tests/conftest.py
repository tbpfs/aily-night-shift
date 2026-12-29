import asyncio

import pytest

from nightshift.desk import Desk
from nightshift.models import create_model


@pytest.fixture
def desk(tmp_path):
    return Desk(tmp_path / "sandbox", create_model("scripted"))


@pytest.fixture
def investigate():
    def run(desk):
        async def collect():
            return [event async for event in desk.investigate()]
        return asyncio.run(collect())
    return run
