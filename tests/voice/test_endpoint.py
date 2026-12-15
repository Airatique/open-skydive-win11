from dataclasses import replace

import pytest

from open_skydive.settings import Timings
from open_skydive.voice.endpoint import Endpoint
from open_skydive.voice.transcription import SpeechUpdate, Word

UTTERANCE = 7
FRAME_MS = 30
WORD_STEP_S = 0.5
WORD_LENGTH_S = 0.4
SPEECH_END_EVERY_UPDATE_HEARD_MS = 0
FOUR_SENTENCES = (
    "Draw three rectangles. Make them blue. Actually, green. And put a circle underneath."
)
FOUR_CLAUSES = "Draw 3 rectangles, make them blue. actually, green, and put a circle underneath."


@pytest.fixture
def timings():
    return Timings(
        snapshot_interval_ms=300,
        pause_snapshot_ms=90,
        correction_pause_ms=150,
        complete_pause_ms=200,
        uncertain_pause_ms=400,
        end_pause_ms=700,
        observe_wait_ms=50,
    )


@pytest.fixture
def endpoint(timings):
    endpoint = Endpoint(timings)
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


def pause(endpoint, silence_ms):
    return endpoint.pause(UTTERANCE, silence_ms, speech_end_ms=SPEECH_END_EVERY_UPDATE_HEARD_MS)


def texts(instructions):
    return [instruction.text for instruction in instructions]


def feed_word_by_word(endpoint, sentence):
    words = sentence.split()
    submitted = []
    for count in range(1, len(words) + 1):
        submitted.extend(endpoint.update(speech(" ".join(words[:count]))))
    return submitted


def test_stable_sentence_is_submitted_without_silence(endpoint):
    instructions = endpoint.update(speech("Draw three rectangles."))

    assert texts(instructions) == ["Draw three rectangles."]
    assert instructions[0].audio.utterance_id == UTTERANCE
    assert instructions[0].audio.start_s == 0.0
    assert instructions[0].audio.end_s == pytest.approx(1.4)
    assert instructions[0].corrects is None


def test_uncertain_sentence_is_not_submitted_by_update(endpoint):
    assert endpoint.update(speech("Draw three", "rectangles.")) == []


def test_four_sentences_are_submitted_before_the_final_update(endpoint):
    submitted = feed_word_by_word(endpoint, FOUR_SENTENCES)

    assert texts(submitted) == [
        "Draw three rectangles.",
        "Make them blue.",
        "Actually, green.",
        "And put a circle underneath.",
    ]
    assert endpoint.update(speech(FOUR_SENTENCES, final=True)) == []


def test_four_clauses_with_commas_split_where_a_new_command_starts(endpoint):
    submitted = feed_word_by_word(endpoint, FOUR_CLAUSES)

    assert texts(submitted) == [
        "Draw 3 rectangles",
        "make them blue.",
        "actually, green",
        "and put a circle underneath.",
    ]


def test_a_comma_before_a_command_needs_the_command_word_stable(endpoint):
    assert endpoint.update(speech("Draw three rectangles,", "make them")) == []


@pytest.mark.parametrize(
    "spoken",
    [
        "Make them red, green, and blue.",
        "Type hello, world.",
        "Draw a box, then a circle.",
        "Actually, make them green.",
    ],
)
def test_a_comma_inside_one_command_does_not_split(endpoint, spoken):
    assert texts(feed_word_by_word(endpoint, spoken)) == [spoken]


def test_a_sentence_of_only_a_marker_waits_for_the_words_after_it(endpoint):
    assert endpoint.update(speech("actually.")) == []
    assert texts(endpoint.update(speech("actually. green."))) == ["actually. green."]


def test_marker_splits_words_before_it_and_keeps_the_marker(endpoint):
    first = endpoint.update(speech("Make them blue, actually green"))
    final = endpoint.update(speech("Make them blue, actually green", final=True))

    assert texts(first) == ["Make them blue"]
    assert first[0].audio.end_s == pytest.approx(1.4)
    assert texts(final) == ["actually green"]
    assert final[0].audio.start_s == pytest.approx(1.5)


def test_uncertain_marker_does_not_split(endpoint):
    assert endpoint.update(speech("Make them blue", "actually green")) == []


def test_marker_inside_a_word_does_not_split(endpoint):
    assert endpoint.update(speech("It is factually green")) == []
    assert endpoint.update(speech("It is factually green.")) != []


def test_two_word_marker_splits_before_its_first_word(endpoint):
    first = endpoint.update(speech("Make it red, no wait blue"))
    final = endpoint.update(speech("Make it red, no wait blue", final=True))

    assert texts(first) == ["Make it red"]
    assert texts(final) == ["no wait blue"]


def test_leading_two_word_marker_is_not_split_apart(endpoint):
    assert endpoint.update(speech("no wait blue")) == []


def test_leading_marker_run_is_not_split_apart(endpoint):
    assert endpoint.update(speech("Actually, no wait blue")) == []


def test_unfinished_phrase_is_held_across_the_final_update(endpoint, timings):
    assert endpoint.update(speech("Open the")) == []
    assert pause(endpoint, timings.end_pause_ms * 10) == []
    final = endpoint.update(speech("Open the", final=True))

    assert final == []
    endpoint.begin(2, permission_open=False)
    assert texts(endpoint.update(speech("browser", final=True, utterance_id=2))) == [
        "Open the browser"
    ]


@pytest.mark.parametrize("ending", ["the", "a", "to", "on", "and", "with", "under", "next", "my"])
def test_unfinished_endings_are_held_at_a_pause(endpoint, ending):
    endpoint.update(speech(f"Click {ending}"))

    assert pause(endpoint, 10_000) == []


def test_complete_words_are_submitted_at_the_complete_pause(endpoint, timings):
    endpoint.update(speech("Open the browser"))

    assert pause(endpoint, timings.complete_pause_ms - FRAME_MS) == []
    instructions = pause(endpoint, timings.complete_pause_ms)

    assert texts(instructions) == ["Open the browser"]
    assert instructions[0].audio.start_s == 0.0
    assert instructions[0].audio.end_s == pytest.approx(1.4)


def test_marker_correction_is_submitted_at_the_correction_pause(endpoint, timings):
    endpoint.update(speech("actually green"))

    assert pause(endpoint, timings.correction_pause_ms - FRAME_MS) == []
    assert texts(pause(endpoint, timings.correction_pause_ms)) == ["actually green"]


def test_marker_alone_is_not_a_correction(endpoint, timings):
    endpoint.update(speech("actually"))

    assert pause(endpoint, timings.uncertain_pause_ms * 10) == []


def test_short_words_after_an_instruction_are_a_correction(endpoint, timings):
    endpoint.update(speech("Make them blue."))
    endpoint.update(speech("Make them blue. green"))

    assert pause(endpoint, timings.correction_pause_ms - FRAME_MS) == []
    assert texts(pause(endpoint, timings.correction_pause_ms)) == ["green"]


def test_short_words_without_an_earlier_instruction_wait_for_the_complete_pause(endpoint, timings):
    endpoint.update(speech("blue"))

    assert pause(endpoint, timings.correction_pause_ms) == []
    assert texts(pause(endpoint, timings.complete_pause_ms)) == ["blue"]


def test_three_words_after_an_instruction_are_not_a_short_correction(endpoint, timings):
    endpoint.update(speech("Make them blue. now bright green"))

    assert pause(endpoint, timings.correction_pause_ms) == []
    assert texts(pause(endpoint, timings.complete_pause_ms)) == ["now bright green"]


def test_the_held_newest_word_alone_is_submitted_at_the_complete_pause(endpoint, timings):
    endpoint.update(speech("Make them", "blue"))

    assert pause(endpoint, timings.complete_pause_ms - FRAME_MS) == []
    assert texts(pause(endpoint, timings.complete_pause_ms)) == ["Make them blue"]


def test_uncertain_tail_is_submitted_at_the_uncertain_pause(endpoint, timings):
    endpoint.update(speech("Make", "them blue"))

    assert pause(endpoint, timings.complete_pause_ms) == []
    assert pause(endpoint, timings.uncertain_pause_ms - FRAME_MS) == []
    assert texts(pause(endpoint, timings.uncertain_pause_ms)) == ["Make them blue"]


def test_trailing_comma_is_submitted_at_the_uncertain_pause_without_the_comma(endpoint, timings):
    endpoint.update(speech("Make them blue,"))

    assert pause(endpoint, timings.complete_pause_ms) == []
    assert pause(endpoint, timings.uncertain_pause_ms - FRAME_MS) == []
    assert texts(pause(endpoint, timings.uncertain_pause_ms)) == ["Make them blue"]


def test_thresholds_follow_the_timings(timings):
    slow = replace(timings, complete_pause_ms=500, uncertain_pause_ms=900)
    endpoint = Endpoint(slow)
    endpoint.begin(UTTERANCE, permission_open=False)
    endpoint.update(speech("Open the browser"))

    assert pause(endpoint, 200) == []
    assert pause(endpoint, 500 - FRAME_MS) == []
    assert texts(pause(endpoint, 500)) == ["Open the browser"]


def test_resumed_speech_keeps_the_words_pending(endpoint, timings):
    endpoint.update(speech("Make them"))
    assert pause(endpoint, timings.complete_pause_ms - FRAME_MS) == []
    assert pause(endpoint, 0) == []
    endpoint.update(speech("Make them blue"))

    assert texts(pause(endpoint, timings.complete_pause_ms)) == ["Make them blue"]


def test_a_pause_waits_for_an_update_that_heard_the_speech_before_it(endpoint, timings):
    endpoint.update(speech("Draw", "three"))
    stale = endpoint.pause(UTTERANCE, timings.complete_pause_ms, speech_end_ms=1900)

    fresh = endpoint.update(speech("Draw three", "rectangles"))

    assert stale == []
    assert texts(fresh) == ["Draw three rectangles"]


def test_a_fresh_update_after_speech_resumed_submits_nothing(endpoint, timings):
    endpoint.update(speech("Draw", "three"))
    endpoint.pause(UTTERANCE, timings.complete_pause_ms, speech_end_ms=1900)
    endpoint.pause(UTTERANCE, 0, speech_end_ms=2000)

    assert endpoint.update(speech("Draw three", "rectangles")) == []


def test_a_fresh_update_before_the_pause_threshold_waits_for_the_pause(endpoint, timings):
    endpoint.pause(UTTERANCE, FRAME_MS, speech_end_ms=1900)

    early = endpoint.update(speech("Draw three", "rectangles"))
    later = endpoint.pause(UTTERANCE, timings.complete_pause_ms, speech_end_ms=1900)

    assert early == []
    assert texts(later) == ["Draw three rectangles"]


def test_pause_with_no_pending_words_returns_nothing(endpoint, timings):
    assert pause(endpoint, timings.end_pause_ms) == []


def test_words_are_submitted_once(endpoint, timings):
    endpoint.update(speech("Open the browser"))
    pause(endpoint, timings.complete_pause_ms)

    assert endpoint.update(speech("Open the browser")) == []
    assert pause(endpoint, timings.end_pause_ms) == []
    assert texts(endpoint.update(speech("Open the browser now.", ""))) == ["now."]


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


def test_a_submitted_word_whose_times_drift_is_not_submitted_again(endpoint, timings):
    endpoint.update(
        SpeechUpdate(
            UTTERANCE,
            1,
            (Word("Draw", 0.04, 0.37), Word("three", 0.37, 0.63)),
            (Word("rectangles.", 0.63, 1.2),),
            final=False,
            heard_s=1.5,
        )
    )
    original = pause(endpoint, timings.uncertain_pause_ms)

    final = endpoint.update(
        SpeechUpdate(
            UTTERANCE,
            2,
            (Word("Draw", 0.04, 0.37), Word("three", 0.37, 0.63), Word("rectangles.", 1.0, 1.5)),
            (),
            final=True,
            heard_s=2.0,
        )
    )

    assert texts(original) == ["Draw three rectangles."]
    assert final == []


def test_instruction_ids_are_new_hex_strings(endpoint):
    instructions = endpoint.update(speech("Make it blue. Make it red."))

    ids = {instruction.instruction_id for instruction in instructions}
    assert len(ids) == 2
    assert all(len(item) == 32 and int(item, 16) >= 0 for item in ids)


def test_changed_words_return_a_correction_of_the_old_instruction(endpoint, timings):
    endpoint.update(speech("Make them", "screen"))
    original = pause(endpoint, timings.uncertain_pause_ms)

    revised = endpoint.update(speech("Make them green"))

    assert texts(original) == ["Make them screen"]
    assert texts(revised) == ["Make them green"]
    assert revised[0].corrects == original[0].instruction_id
    assert revised[0].instruction_id != original[0].instruction_id
    assert revised[0].audio.start_s == 0.0
    assert revised[0].audio.end_s == pytest.approx(1.4)


def test_the_same_revision_is_sent_once(endpoint, timings):
    endpoint.update(speech("Make them", "screen"))
    pause(endpoint, timings.uncertain_pause_ms)
    endpoint.update(speech("Make them green"))

    assert endpoint.update(speech("Make them green")) == []


def test_a_revision_waits_until_the_submitted_words_are_stable(endpoint, timings):
    endpoint.update(speech("Make them", "screen"))
    original = pause(endpoint, timings.uncertain_pause_ms)

    still_uncertain = endpoint.update(speech("Make them", "green"))
    revised = endpoint.update(speech("Make them green and"))

    assert still_uncertain == []
    assert texts(revised) == ["Make them green"]
    assert revised[0].corrects == original[0].instruction_id


def test_case_and_punctuation_changes_are_not_revisions(endpoint):
    endpoint.update(speech("make them blue."))

    assert endpoint.update(speech("Make them blue!")) == []


def test_revision_of_a_sentence_before_a_new_sentence(endpoint, timings):
    endpoint.update(speech("Make them", "blew."))
    first = pause(endpoint, timings.uncertain_pause_ms)
    second = endpoint.update(speech("Make them blue. Now green."))

    assert second[0].corrects == first[0].instruction_id
    assert texts(second) == ["Make them blue.", "Now green."]
    assert second[1].corrects is None


def test_permission_utterance_returns_nothing_before_the_final_update(timings):
    endpoint = Endpoint(timings)
    endpoint.begin(UTTERANCE, permission_open=True)

    assert endpoint.update(speech("Approve.")) == []
    assert pause(endpoint, timings.end_pause_ms) == []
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
def test_permission_final_update_returns_one_whole_answer(timings, spoken, answer):
    endpoint = Endpoint(timings)
    endpoint.begin(UTTERANCE, permission_open=True)

    instructions = endpoint.update(speech(spoken, final=True))

    assert texts(instructions) == [spoken]
    assert instructions[0].audio.start_s == 0.0
    assert instructions[0].audio.end_s == pytest.approx(
        (len(spoken.split()) - 1) * WORD_STEP_S + WORD_LENGTH_S
    )


def test_permission_final_update_without_words_returns_nothing(timings):
    endpoint = Endpoint(timings)
    endpoint.begin(UTTERANCE, permission_open=True)

    assert endpoint.update(speech("", final=True)) == []


def test_update_for_an_unknown_utterance_fails(endpoint):
    with pytest.raises(ValueError, match="utterance"):
        endpoint.update(speech("Make it blue.", utterance_id=99))


def test_pause_for_an_unknown_utterance_fails(endpoint):
    with pytest.raises(ValueError, match="utterance"):
        endpoint.pause(99, 200, speech_end_ms=0)


def test_update_after_the_final_update_fails(endpoint):
    endpoint.update(speech("Make it blue.", final=True))

    with pytest.raises(ValueError, match="utterance"):
        endpoint.update(speech("Make it blue.", final=True))


def test_begin_twice_for_one_utterance_fails(endpoint):
    with pytest.raises(ValueError, match="utterance"):
        endpoint.begin(UTTERANCE, permission_open=False)


def test_begin_takes_the_permission_state_only_by_keyword(timings):
    endpoint = Endpoint(timings)

    with pytest.raises(TypeError):
        endpoint.begin(UTTERANCE, False)


def test_a_late_final_update_works_after_a_new_utterance_begins(endpoint):
    endpoint.begin(UTTERANCE + 1, permission_open=False)

    final = endpoint.update(speech("Make it blue", final=True))

    assert texts(final) == ["Make it blue"]


def test_discard_drops_every_utterance(endpoint):
    endpoint.update(speech("Make it blue"))

    endpoint.discard()

    with pytest.raises(ValueError, match="utterance"):
        endpoint.update(speech("Make it blue."))
    with pytest.raises(ValueError, match="utterance"):
        pause(endpoint, 200)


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
    assert pause(endpoint, 1000) == []
    assert endpoint.update(speech(text, final=True)) == []
    endpoint.begin(2, permission_open=False)
    result = endpoint.update(speech("Alice", utterance_id=2, final=True))
    assert texts(result) == ["Alice" if text == "Um." else f"{text} Alice"]


def test_recorded_pauses_hold_the_subject_and_predicate_until_the_value(endpoint):
    assert endpoint.update(speech("Second one.")) == []
    assert pause(endpoint, 700) == []
    assert endpoint.update(speech("Second one. should say")) == []
    assert pause(endpoint, 700) == []
    first = endpoint.update(speech("Second one. should say Bob. Actually, make the left one"))
    assert texts(first) == ["Second one. should say Bob."]
    assert pause(endpoint, 700) == []
    final = endpoint.update(
        speech("Second one should say Bob. Actually, make the left one yellow.", final=True)
    )
    assert texts(final) == ["Actually, make the left one yellow."]
