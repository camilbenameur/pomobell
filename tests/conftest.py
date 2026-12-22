import pytest

from pomobell.engine import Engine
from pomobell.schedule import Schedule
from pomobell.store import Store, Timer

ROOM, SERVER = 10, 1
# 100 s focus, 20 s break, 50 s long break after 2 rounds.
SCHEDULE = Schedule(focus=100, short_break=20, long_break=50, rounds=2)


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000

    def __call__(self) -> float:
        return self.now + 0.9  # the engine works in whole seconds


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def database(tmp_path):
    return tmp_path / "data" / "pomobell.db"


@pytest.fixture
def engine(database, clock):
    return Engine(Store(database), clock)


@pytest.fixture
def make_timer(engine):
    def make(**settings) -> Timer:
        timer = Timer(ROOM, SERVER, SCHEDULE, **settings)
        engine.create(timer)
        return timer

    return make
