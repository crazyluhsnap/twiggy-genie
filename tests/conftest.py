import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
_d = tempfile.mkdtemp(prefix="twiggy-test-")
os.environ["TWIGGY_DB"] = os.path.join(_d, "t.db")
os.environ["WEATHER_ENABLED"] = "0"
os.environ["SIM_SECONDS_PER_MINUTE"] = "0.02"
os.environ["GENIE_BRAIN"] = "rules"

import pytest  # noqa: E402

from app import auth, seed  # noqa: E402
from app.db import db  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _seed():
    seed.seed_if_empty()


@pytest.fixture
def mk():
    def make(diet="nonveg", allergens=(), city="Bengaluru", budget=500):
        return auth.create_user(diet=diet, allergens=list(allergens), city=city, budget=budget, is_eval=True)
    return make


def find_dish(where: str, params=()):
    with db() as conn:
        row = conn.execute(f"SELECT d.* FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id WHERE {where} LIMIT 1", params).fetchone()
    assert row, f"no dish for {where}"
    return dict(row)


@pytest.fixture
def dish():
    return find_dish
