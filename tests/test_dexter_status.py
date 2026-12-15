import pytest
from dexter_client import Discovery, ServerAddress
from vla_client.session import ApiError, KeyRefused, ModelInfo, ModelState, ProbeOutcome

from open_skydive.dexter_status import OFF_TEXT, check_dexter

LOCAL = ServerAddress("ws://127.0.0.1:8765/ws", None)
HOSTED = ServerAddress("https://api.example.com", "the-key")


def model(state, ready_in_s=None, default=True, name="dexter"):
    return ModelInfo(name, default, 8, state, ready_in_s)


def never_called(*args):
    raise AssertionError("this check must not run")


def test_no_address_says_dexter_is_off():
    assert check_dexter(None, list_models=never_called, find=never_called) == OFF_TEXT


@pytest.mark.parametrize("outcome", [ProbeOutcome.FOUND, ProbeOutcome.BUSY])
def test_a_local_server_that_answers_is_fine(outcome):
    seen = []

    def find(url, key):
        seen.append((url, key))
        return Discovery(url, outcome, "answers")

    assert check_dexter(LOCAL, list_models=never_called, find=find) is None
    assert seen == [("ws://127.0.0.1:8765/ws", None)]


@pytest.mark.parametrize("outcome", [ProbeOutcome.NONE, ProbeOutcome.KEY_REFUSED])
def test_a_local_server_that_does_not_answer_names_why(outcome):
    def find(url, key):
        return Discovery(url, outcome, "nothing answers there: refused")

    text = check_dexter(LOCAL, list_models=never_called, find=find)

    assert text == (
        "Dexter does not answer at ws://127.0.0.1:8765/ws: nothing answers there: refused. "
        "The agent clicks by pixel until it does."
    )


def test_a_ready_hosted_model_is_fine():
    models = [model(ModelState.COLD, default=False, name="other"), model(ModelState.READY)]
    assert check_dexter(HOSTED, list_models=lambda address: models, find=never_called) is None


@pytest.mark.parametrize(
    ("state", "ready_in_s", "text"),
    [
        (
            ModelState.STARTING,
            40,
            "Dexter is starting, ready in about 40 s. The agent clicks by pixel until then.",
        ),
        (ModelState.COLD, None, "Dexter is cold. The agent clicks by pixel until then."),
    ],
)
def test_a_hosted_model_that_is_not_ready_says_its_state(state, ready_in_s, text):
    models = [model(state, ready_in_s)]
    assert check_dexter(HOSTED, list_models=lambda address: models, find=never_called) == text


def test_a_hosted_list_with_no_default_model_says_so():
    models = [model(ModelState.READY, default=False)]
    text = check_dexter(HOSTED, list_models=lambda address: models, find=never_called)
    assert (
        text
        == "Dexter at https://api.example.com names no default model. The agent clicks by pixel until it does."
    )


@pytest.mark.parametrize(
    "error",
    [
        ApiError("cannot reach the API at https://api.example.com: timed out"),
        KeyRefused("Invalid token", 401),
    ],
)
def test_a_hosted_api_error_is_shown(error):
    def list_models(address):
        raise error

    text = check_dexter(HOSTED, list_models=list_models, find=never_called)

    assert (
        text
        == f"Dexter at https://api.example.com is unavailable: {error}. The agent clicks by pixel until it answers."
    )
