import pytest

from semantic import fixture_db, model as semantic_model


@pytest.fixture(scope="session")
def model():
    return semantic_model.load()


@pytest.fixture(scope="session")
def duck(model):
    connection = fixture_db.connect(model)
    yield connection
    connection.close()
