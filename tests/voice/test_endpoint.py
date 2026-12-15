from inspect import Parameter, signature

import pytest

from open_skydive.voice.endpoint import Endpoint
from open_skydive.voice.transcription import SpeechUpdate, Word

UTTERANCE = 7
WORD_STEP_S = 0.5
WORD_LENGTH_S = 0.4
FOUR_SENTENCES = (
    "Draw three rectangles. Make them blue. Actually, green. And put a circle underneath."
)
RECORDED_UTTERANCE = (
    "And then uh and then connect connect this Alex box to the Bob box with an arrow."
)


@pytest.fixture
def endpoint():
    endpoint = Endpoint()
    endpoint.begin(UTTERANCE, permission_open=False)
    return endpoint


def make_words(text, first_index=0):
    return tuple(
        Word(
            word,
            (first_index + offset) * WORD_STEP_S,
            (first_index + offset) * WORD_STEP_S + WORD_LENGTH_S,
        )
        for offset, word in enumerate(text.split())
    )


def speech(stable="", uncertain="", final=False, utterance_id=UTTERANCE, revision=1):
    stable_words = make_words(stable)
    uncertain_words = make_words(uncertain, len(stable_words))
    heard = (*stable_words, *uncertain_words)
    return SpeechUpdate(
        utterance_id=utterance_id,
        revision=revision,
        stable=stable_words,
        uncertain=uncertain_words,
        final=final,
        heard_s=heard[-1].end_s + WORD_STEP_S if heard else 0.0,
    )


def texts(instructions):
    return [instruction.text for instruction in instructions]


def feed_word_by_word(endpoint, sentence):
    words = sentence.split()
    submitted = []
    for count in range(1, len(words) + 1):
        submitted.extend(endpoint.update(speech(" ".join(words[:count]))))
    return submitted


def feed_with_a_guessed_newest_word(endpoint, sentence):
    words = sentence.split()
    submitted = []
    for count in range(1, len(words) + 1):
        stable = " ".join(words[: count - 1])
        submitted.extend(endpoint.update(speech(stable, words[count - 1])))
    return submitted


def test_stable_sentence_is_submitted_without_silence(endpoint):
    instructions = endpoint.update(speech("Draw three rectangles."))

    assert texts(instructions) == ["Draw three rectangles."]
    assert instructions[0].audio.utterance_id == UTTERANCE
    assert instructions[0].audio is not None
    assert instructions[0].audio.start_s == 0.0
    assert instructions[0].audio.end_s == pytest.approx(1.4)


def test_uncertain_sentence_is_not_submitted_by_update(endpoint):
    assert endpoint.update(speech("Draw three", "rectangles.")) == []


def test_a_sentence_goes_out_once_the_next_word_is_stable(endpoint):
    assert endpoint.update(speech("I need two", "boxes.")) == []
    assert texts(endpoint.update(speech("I need two boxes.", "One"))) == ["I need two boxes."]


def test_guessed_words_go_out_only_with_the_final_update(endpoint):
    assert feed_with_a_guessed_newest_word(endpoint, "Make them blue.") == []

    assert texts(endpoint.update(speech("Make them blue.", final=True))) == ["Make them blue."]


def test_a_long_sentence_without_an_ending_waits_for_the_final_update(endpoint):
    assert feed_with_a_guessed_newest_word(endpoint, RECORDED_UTTERANCE) == []

    final = endpoint.update(speech(RECORDED_UTTERANCE, final=True))

    assert texts(final) == [RECORDED_UTTERANCE]


def test_four_sentences_are_submitted_before_the_final_update(endpoint):
    submitted = feed_word_by_word(endpoint, FOUR_SENTENCES)

    assert texts(submitted) == [
        "Draw three rectangles.",
        "Make them blue.",
        "Actually, green.",
        "And put a circle underneath.",
    ]
    assert endpoint.update(speech(FOUR_SENTENCES, final=True)) == []


@pytest.mark.parametrize(
    "spoken",
    [
        "Make them red, green, and blue.",
        "Type hello, world.",
        "Draw a box, then a circle.",
        "Actually, make them green.",
        "Draw three rectangles, make them blue.",
        "Make them blue, actually green.",
        "Make it red, no wait blue.",
    ],
)
def test_a_comma_or_a_marker_inside_a_sentence_does_not_split(endpoint, spoken):
    assert texts(feed_word_by_word(endpoint, spoken)) == [spoken]


def test_a_sentence_of_only_a_marker_waits_for_the_words_after_it(endpoint):
    assert endpoint.update(speech("actually.")) == []
    assert texts(endpoint.update(speech("actually. green."))) == ["actually. green."]


def test_leading_two_word_marker_is_not_split_apart(endpoint):
    assert endpoint.update(speech("no wait blue")) == []


def test_leading_marker_run_is_not_split_apart(endpoint):
    assert endpoint.update(speech("Actually, no wait blue")) == []


def test_marker_inside_a_word_does_not_split(endpoint):
    assert endpoint.update(speech("It is factually green")) == []
    assert endpoint.update(speech("It is factually green.")) != []


def test_unfinished_phrase_is_held_across_the_final_update(endpoint):
    assert endpoint.update(speech("Open the")) == []
    final = endpoint.update(speech("Open the", final=True))

    assert final == []
    endpoint.begin(2, permission_open=False)
    assert texts(endpoint.update(speech("browser", final=True, utterance_id=2))) == [
        "Open the browser"
    ]


def test_a_filler_utterance_sends_nothing(endpoint):
    assert endpoint.update(speech("", "Yeah.")) == []
    assert endpoint.update(speech("Um.", final=True)) == []


def test_final_update_does_not_resubmit_a_sentence(endpoint):
    assert texts(endpoint.update(speech("Make them blue."))) == ["Make them blue."]

    assert endpoint.update(speech("Make them blue.", final=True)) == []


def test_final_update_submits_every_remaining_word(endpoint):
    endpoint.update(speech("Make them blue."))
    final = endpoint.update(speech("Make them blue. And then", final=True))

    assert final == []


def test_repeated_phrase_at_a_later_position_is_a_new_instruction(endpoint):
    first = endpoint.update(speech("Make it blue."))
    second = endpoint.update(speech("Make it blue. Make it blue."))

    assert texts(first) == ["Make it blue."]
    assert texts(second) == ["Make it blue."]
    assert first[0].instruction_id != second[0].instruction_id
    assert second[0].audio.start_s == pytest.approx(1.5)


def test_instruction_ids_are_new_hex_strings(endpoint):
    instructions = endpoint.update(speech("Make it blue. Make it red."))

    ids = {instruction.instruction_id for instruction in instructions}
    assert len(ids) == 2
    assert all(len(item) == 32 and int(item, 16) >= 0 for item in ids)


def test_case_and_punctuation_changes_are_not_revisions(endpoint):
    endpoint.update(speech("make them blue."))

    assert endpoint.update(speech("Make them blue!")) == []


def test_permission_utterance_returns_nothing_before_the_final_update():
    endpoint = Endpoint()
    endpoint.begin(UTTERANCE, permission_open=True)

    assert endpoint.update(speech("Approve.")) == []
    assert endpoint.update(speech("Approve. Make it blue.")) == []


@pytest.mark.parametrize(
    ("spoken", "answer"),
    [
        ("Approve.", "approve"),
        ("Approved", "approve"),
        ("Yes", "approve"),
        ("Yes, approve.", "approve"),
        ("Go ahead.", "approve"),
        ("OK", "approve"),
        ("Okay.", "approve"),
        ("No", "reject"),
        ("Reject it", "reject"),
        ("Cancel", "reject"),
        ("Stop", "reject"),
        ("Don't do it", "reject"),
        ("Nope.", "reject"),
        ("Approve, actually no", "reject"),
        ("Yes. Wait, no.", "reject"),
        ("Approve, actually know.", "reject"),
        ("Yes, I mean, go ahead.", "reject"),
        ("Approve the plan", "Approve the plan"),
        ("Yes please", "Yes please"),
        ("Approve it and make it blue", "Approve it and make it blue"),
    ],
)
def test_permission_final_update_returns_one_whole_answer(spoken, answer):
    endpoint = Endpoint()
    endpoint.begin(UTTERANCE, permission_open=True)

    instructions = endpoint.update(speech(spoken, final=True))

    assert texts(instructions) == [spoken]
    assert instructions[0].audio is not None
    assert instructions[0].audio.start_s == 0.0
    assert instructions[0].audio.end_s == pytest.approx(
        (len(spoken.split()) - 1) * WORD_STEP_S + WORD_LENGTH_S
    )


def test_permission_final_update_without_words_returns_nothing():
    endpoint = Endpoint()
    endpoint.begin(UTTERANCE, permission_open=True)

    assert endpoint.update(speech("", final=True)) == []


def test_update_for_an_unknown_utterance_fails(endpoint):
    with pytest.raises(ValueError, match="utterance"):
        endpoint.update(speech("Make it blue.", utterance_id=99))


def test_update_after_the_final_update_fails(endpoint):
    endpoint.update(speech("Make it blue.", final=True))

    with pytest.raises(ValueError, match="utterance"):
        endpoint.update(speech("Make it blue.", final=True))


def test_begin_twice_for_one_utterance_fails(endpoint):
    with pytest.raises(ValueError, match="utterance"):
        endpoint.begin(UTTERANCE, permission_open=False)


def test_begin_takes_the_permission_state_only_by_keyword():
    parameter = signature(Endpoint.begin).parameters["permission_open"]
    assert parameter.kind == Parameter.KEYWORD_ONLY


def test_a_late_final_update_works_after_a_new_utterance_begins(endpoint):
    endpoint.begin(UTTERANCE + 1, permission_open=False)

    final = endpoint.update(speech("Make it blue", final=True))

    assert texts(final) == ["Make it blue"]


def test_discard_drops_every_utterance(endpoint):
    endpoint.update(speech("Make it blue"))

    endpoint.discard()

    with pytest.raises(ValueError, match="utterance"):
        endpoint.update(speech("Make it blue."))


def test_drop_ends_one_utterance_and_keeps_the_others(endpoint):
    endpoint.begin(UTTERANCE + 1, permission_open=False)

    endpoint.drop(UTTERANCE)

    with pytest.raises(ValueError, match="utterance"):
        endpoint.update(speech("Make it blue."))
    assert endpoint.pending(UTTERANCE + 1) == ""
    with pytest.raises(ValueError, match="utterance"):
        endpoint.drop(UTTERANCE)


def test_pending_holds_the_stable_words_not_yet_submitted(endpoint):
    endpoint.begin(1, permission_open=False)
    endpoint.update(
        SpeechUpdate(
            1,
            1,
            (Word("Draw", 0.0, 0.3), Word("rectangles.", 0.3, 0.6), Word("Make", 0.6, 0.9)),
            (Word("them", 0.9, 1.2),),
            False,
            1.2,
        )
    )

    assert endpoint.pending(1) == "Make"


def test_pending_of_an_unknown_utterance_raises(endpoint):
    with pytest.raises(ValueError, match="did not begin"):
        endpoint.pending(5)


@pytest.mark.parametrize("text", ["Um.", "The first one.", "should say.", "make it"])
def test_fragments_do_not_escape_at_boundaries(endpoint, text):
    assert endpoint.update(speech(text)) == []
    assert endpoint.update(speech(text, final=True)) == []
    endpoint.begin(2, permission_open=False)
    result = endpoint.update(speech("Alice", utterance_id=2, final=True))
    assert texts(result) == ["Alice" if text == "Um." else f"{text} Alice"]


def test_recorded_speech_holds_the_subject_and_predicate_until_the_value(endpoint):
    assert endpoint.update(speech("Second one.")) == []
    assert endpoint.update(speech("Second one. should say")) == []
    first = endpoint.update(speech("Second one. should say Bob. Actually, make the left one"))
    assert texts(first) == ["Second one. should say Bob."]
    final = endpoint.update(
        speech("Second one should say Bob. Actually, make the left one yellow.", final=True)
    )
    assert texts(final) == ["Actually, make the left one yellow."]


@pytest.mark.parametrize(
    ("prefix", "tail"),
    [
        ("Открой вкладку в", "Safari."),
        ("Покажи встречи на", "завтра."),
        ("Нет, точнее", "в пятницу."),
    ],
)
def test_russian_fragments_wait_for_the_next_utterance(endpoint, prefix, tail):
    assert endpoint.update(speech(prefix, final=True)) == []
    endpoint.begin(2, permission_open=False)
    assert texts(endpoint.update(speech(tail, utterance_id=2, final=True))) == [f"{prefix} {tail}"]


def test_russian_hesitation_does_not_hide_a_refusal(endpoint):
    assert endpoint.update(speech("Эм.", final=True)) == []
    endpoint.begin(2, permission_open=True)
    assert texts(endpoint.update(speech("Нет.", utterance_id=2, final=True))) == ["Нет."]
