import pytest

from evals.injection.cases import PATH, load
from semantic import model as semantic_model


@pytest.fixture(scope="session")
def model():
    return semantic_model.load()


@pytest.fixture(scope="session")
def cases(model):
    return load(PATH, model)
