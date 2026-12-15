import base64
import threading

import pytest

from open_skydive.agent.conversation import Conversation, Instruction
from open_skydive.agent.model import ModelReply

JPEG = b"\xff\xd8first-frame\xff\xd9"
NEWER_JPEG = b"\xff\xd8second-frame\xff\xd9"
SCHEMA = {"title": "Reply", "type": "object"}


def make_conversation() -> Conversation:
    return Conversation("Plan desktop work.", SCHEMA)


def image_parts(message: dict) -> list[dict]:
    content = message["content"]
    if isinstance(content, str):
        return []
    return [part for part in content if part["type"] == "input_image"]


def text_of(message: dict) -> str:
    content = message["content"]
    if isinstance(content, str):
        return content
    return "\n".join(part["text"] for part in content if part["type"] == "input_text")


def test_system_message_holds_prompt_and_schema():
    conversation = make_conversation()

    messages = conversation.messages("state", JPEG)

    assert messages[0]["role"] == "system"
    assert "Plan desktop work." in messages[0]["content"]
    assert '"title":"Reply"' in messages[0]["content"]


def test_last_user_message_carries_state_and_jpeg():
    conversation = make_conversation()
    conversation.add_user("open the notes app", None)

    messages = conversation.messages("batch idle", JPEG)

    last = messages[-1]
    assert last["role"] == "user"
    assert "open the notes app" in text_of(last)
    assert "batch idle" in text_of(last)
    [image] = image_parts(last)
    expected = "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()
    assert image["image_url"] == expected


def test_turns_keep_their_order_and_text():
    conversation = make_conversation()
    conversation.add_user("write a heading", None)
    conversation.add_reply(ModelReply('{"kind": "continue"}', ()))
    conversation.add_user("make it bold instead", None)
    conversation.add_user("and center it", None)

    messages = conversation.messages("state", JPEG)

    roles = [message["role"] for message in messages]
    assert roles == ["system", "user", "assistant", "user", "user"]
    assert "write a heading" in text_of(messages[1])
    assert messages[2]["content"] == '{"kind": "continue"}'
    assert "make it bold instead" in text_of(messages[3])
    assert "and center it" in text_of(messages[4])


def test_text_is_preserved_byte_for_byte():
    conversation = make_conversation()
    text = '  type "naïve café"\n  and a second line  '
    conversation.add_user(text, None)

    messages = conversation.messages("state", JPEG)

    assert text in text_of(messages[-1])


def test_answer_is_tied_to_its_question_in_the_text():
    conversation = make_conversation()
    conversation.add_reply(ModelReply('{"kind": "ask", "text": "Which file?", "choices": []}', ()))
    conversation.add_user("the red one", "q-7")

    messages = conversation.messages("state", JPEG)

    answer = text_of(messages[-1])
    assert "Answer to your question: the red one" in answer
    assert "q-7" not in answer
    assert "the red one" in answer


def test_plain_correction_is_not_marked_as_an_answer():
    conversation = make_conversation()
    conversation.add_user("use a bigger font", None)

    messages = conversation.messages("state", JPEG)

    assert "answer" not in text_of(messages[-1]).lower()


def test_only_the_newest_user_message_has_an_image():
    conversation = make_conversation()
    conversation.add_user("start", None)
    conversation.messages("old state", JPEG)
    conversation.add_reply(ModelReply('{"kind": "continue"}', ()))
    conversation.add_user("change it", None)

    messages = conversation.messages("new state", NEWER_JPEG)

    assert [len(image_parts(message)) for message in messages] == [0, 0, 0, 1]
    assert "old state" in text_of(messages[1])
    assert "new state" in text_of(messages[-1])


def test_step_result_shown_in_turn_one_is_still_in_history_in_turn_three():
    conversation = make_conversation()
    conversation.add_user("start", None)
    conversation.messages("a failed: impossible", JPEG)
    conversation.add_reply(ModelReply('{"kind": "continue"}', ()))
    conversation.messages("batch running", JPEG)
    conversation.add_reply(ModelReply('{"kind": "continue"}', ()))

    messages = conversation.messages("batch idle", NEWER_JPEG)

    history = "".join(text_of(message) for message in messages[:-1])
    assert history.count("a failed: impossible") == 1
    assert history.count("batch running") == 1
    assert [message["role"] for message in messages] == [
        "system",
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
    ]
    assert sum(len(image_parts(message)) for message in messages) == 1


def test_state_is_attached_after_an_assistant_reply():
    conversation = make_conversation()
    conversation.add_user("start", None)
    conversation.add_reply(ModelReply('{"kind": "continue"}', ()))

    messages = conversation.messages("batch running", JPEG)

    assert [message["role"] for message in messages] == [
        "system",
        "user",
        "assistant",
        "user",
    ]
    assert "batch running" in text_of(messages[-1])
    assert len(image_parts(messages[-1])) == 1
    assert image_parts(messages[1]) == []


def test_repeated_calls_do_not_duplicate_state():
    conversation = make_conversation()
    conversation.add_user("start", None)

    first = conversation.messages("same state", JPEG)
    second = conversation.messages("same state", JPEG)

    assert first == second
    assert text_of(second[-1]).count("same state") == 1
    assert sum(len(image_parts(message)) for message in second) == 1


def test_returned_messages_do_not_alias_stored_history():
    conversation = make_conversation()
    conversation.add_user("start", None)
    messages = conversation.messages("state", JPEG)

    messages.clear()

    assert len(conversation.messages("state", JPEG)) == 2


def test_blank_user_text_is_rejected():
    conversation = make_conversation()

    with pytest.raises(ValueError, match="text"):
        conversation.add_user("   ", None)


def test_blank_question_id_is_rejected():
    conversation = make_conversation()

    with pytest.raises(ValueError, match="question_id"):
        conversation.add_user("yes", "")


def test_blank_reply_is_rejected():
    conversation = make_conversation()

    with pytest.raises(ValueError, match="text"):
        conversation.add_reply(ModelReply("", ()))


def test_empty_jpeg_is_rejected():
    conversation = make_conversation()
    conversation.add_user("start", None)

    with pytest.raises(ValueError, match="jpeg"):
        conversation.messages("state", b"")


def make_instruction(instruction_id: str, text: str, corrects: str | None = None) -> Instruction:
    return Instruction(instruction_id, text, None, corrects)


def test_plain_instruction_matches_add_user():
    by_instruction = make_conversation()
    by_user = make_conversation()

    by_instruction.add_instruction(make_instruction("i-1", "make them clean"))
    by_user.add_user("make them clean", None)

    assert by_instruction.messages("state", JPEG) == by_user.messages("state", JPEG)


def test_correction_names_the_old_and_the_new_text():
    conversation = make_conversation()
    conversation.add_instruction(make_instruction("i-1", "make them clean"))
    conversation.add_reply(ModelReply('{"kind": "continue"}', ()))

    conversation.add_instruction(make_instruction("i-2", "make them green", "i-1"))

    last = text_of(conversation.messages("state", JPEG)[-1])
    assert (
        'Correction of a misheard instruction: I said "make them green", not "make them clean".'
        in last
    )


def test_second_correction_names_the_newest_text():
    conversation = make_conversation()
    conversation.add_instruction(make_instruction("i-1", "make them clean"))
    conversation.add_instruction(make_instruction("i-2", "make them green", "i-1"))

    conversation.add_instruction(make_instruction("i-3", "make them gray", "i-1"))

    last = text_of(conversation.messages("state", JPEG)[-1])
    assert 'I said "make them gray", not "make them green".' in last


def test_correction_of_an_unknown_instruction_is_rejected():
    conversation = make_conversation()
    conversation.add_instruction(make_instruction("i-1", "make them clean"))
    version = conversation.version

    with pytest.raises(ValueError, match="i-9"):
        conversation.add_instruction(make_instruction("i-2", "make them green", "i-9"))

    assert conversation.version == version


def test_repeated_instruction_id_is_rejected():
    conversation = make_conversation()
    conversation.add_instruction(make_instruction("i-1", "make them clean"))
    version = conversation.version

    with pytest.raises(ValueError, match="i-1"):
        conversation.add_instruction(make_instruction("i-1", "make them green"))

    assert conversation.version == version


def test_answer_matches_add_user_with_its_question():
    by_answer = make_conversation()
    by_user = make_conversation()

    by_answer.add_answer(make_instruction("i-1", "Agenda"), "q-1")
    by_user.add_user("Agenda", "q-1")

    assert by_answer.messages("state", JPEG) == by_user.messages("state", JPEG)


def test_an_answer_can_be_corrected_by_its_id():
    conversation = make_conversation()
    conversation.add_answer(make_instruction("i-1", "Draft"), "q-1")

    conversation.add_instruction(make_instruction("i-2", "Craft", "i-1"))

    last = text_of(conversation.messages("state", JPEG)[-1])
    assert 'I said "Craft", not "Draft".' in last


def test_a_revision_cannot_answer_a_question():
    conversation = make_conversation()
    conversation.add_instruction(make_instruction("i-1", "make them clean"))
    version = conversation.version

    with pytest.raises(ValueError, match="i-2"):
        conversation.add_answer(make_instruction("i-2", "make them green", "i-1"), "q-1")

    assert conversation.version == version


def test_an_answer_with_a_used_id_is_rejected():
    conversation = make_conversation()
    conversation.add_instruction(make_instruction("i-1", "make them clean"))
    version = conversation.version

    with pytest.raises(ValueError, match="i-1"):
        conversation.add_answer(make_instruction("i-1", "Agenda"), "q-1")

    assert conversation.version == version


def test_blank_instruction_text_is_rejected():
    conversation = make_conversation()

    with pytest.raises(ValueError, match="text"):
        conversation.add_instruction(make_instruction("i-1", " "))


def test_fork_starts_with_the_same_messages():
    conversation = make_conversation()
    conversation.add_instruction(make_instruction("i-1", "draw a box"))
    conversation.messages("old state", JPEG)

    fork = conversation.fork()

    assert fork.messages("old state", JPEG) == conversation.messages("old state", JPEG)


def test_changes_to_the_fork_never_reach_the_original():
    conversation = make_conversation()
    conversation.add_instruction(make_instruction("i-1", "draw a box"))
    before = conversation.messages("state", JPEG)
    version = conversation.version
    fork = conversation.fork()

    fork.add_reply(ModelReply('{"kind": "continue"}', ()))
    fork.add_user("make it red", None)
    fork.add_instruction(make_instruction("i-2", "make it blue", "i-1"))
    fork.messages("fork state", NEWER_JPEG)

    assert conversation.version == version
    assert conversation.messages("state", JPEG) == before


def test_changes_to_the_original_never_reach_the_fork():
    conversation = make_conversation()
    conversation.add_instruction(make_instruction("i-1", "draw a box"))
    fork = conversation.fork()
    before = fork.messages("state", JPEG)
    version = fork.version

    conversation.add_reply(ModelReply('{"kind": "continue"}', ()))
    conversation.add_user("make it red", None)
    conversation.add_instruction(make_instruction("i-2", "make it blue", "i-1"))
    conversation.messages("other state", NEWER_JPEG)

    assert fork.version == version
    assert fork.messages("state", JPEG) == before


def test_shown_state_is_not_shared_between_fork_and_original():
    conversation = make_conversation()
    conversation.add_user("start", None)
    conversation.messages("original state", JPEG)
    fork = conversation.fork()
    fork.messages("fork state", JPEG)

    conversation.add_reply(ModelReply('{"kind": "continue"}', ()))
    fork.add_reply(ModelReply('{"kind": "continue"}', ()))

    original_history = "".join(text_of(m) for m in conversation.messages("next", JPEG)[:-1])
    fork_history = "".join(text_of(m) for m in fork.messages("next", JPEG)[:-1])
    assert "original state" in original_history
    assert "fork state" not in original_history
    assert "fork state" in fork_history
    assert "original state" not in fork_history


def test_fork_keeps_the_stored_text_of_instructions():
    conversation = make_conversation()
    conversation.add_instruction(make_instruction("i-1", "make them clean"))
    fork = conversation.fork()

    fork.add_instruction(make_instruction("i-2", "make them green", "i-1"))
    conversation.add_instruction(make_instruction("i-3", "make them gray", "i-1"))

    assert 'I said "make them gray", not "make them clean".' in text_of(
        conversation.messages("s", JPEG)[-1]
    )
    assert 'I said "make them green", not "make them clean".' in text_of(
        fork.messages("s", JPEG)[-1]
    )
    fork.add_instruction(make_instruction("i-3", "make them red", "i-1"))
    assert 'I said "make them red", not "make them green".' in text_of(fork.messages("s", JPEG)[-1])


def test_version_changes_on_each_added_turn():
    conversation = make_conversation()
    seen = [conversation.version]

    conversation.add_user("one", None)
    seen.append(conversation.version)
    conversation.add_instruction(make_instruction("i-1", "two"))
    seen.append(conversation.version)
    conversation.add_instruction(make_instruction("i-2", "three", "i-1"))
    seen.append(conversation.version)
    conversation.add_reply(ModelReply('{"kind": "continue"}', ()))
    seen.append(conversation.version)

    assert len(set(seen)) == len(seen)


def test_version_does_not_change_on_messages():
    conversation = make_conversation()
    conversation.add_user("one", None)
    version = conversation.version

    conversation.messages("a", JPEG)
    conversation.messages("b", NEWER_JPEG)

    assert conversation.version == version


def test_fork_starts_with_the_version_of_its_original():
    conversation = make_conversation()
    conversation.add_user("one", None)
    conversation.add_reply(ModelReply('{"kind": "continue"}', ()))

    fork = conversation.fork()

    assert fork.version == conversation.version


def test_reply_reasoning_items_come_before_that_reply_unchanged():
    conversation = make_conversation()
    conversation.add_user("start", None)
    first = ({"type": "reasoning", "id": "rs_1", "encrypted_content": "opaque-1"},)
    second = (
        {"type": "reasoning", "id": "rs_2", "encrypted_content": "opaque-2"},
        {"type": "reasoning", "id": "rs_3", "summary": [], "encrypted_content": "opaque-3"},
    )
    conversation.messages("state a", JPEG)
    conversation.add_reply(ModelReply('{"kind": "continue"}', first))
    conversation.messages("state b", JPEG)
    conversation.add_reply(ModelReply('{"kind": "continue"}', second))

    messages = conversation.messages("state c", NEWER_JPEG)

    assert [message.get("role", message.get("type")) for message in messages] == [
        "system",
        "user",
        "reasoning",
        "assistant",
        "user",
        "reasoning",
        "reasoning",
        "assistant",
        "user",
    ]
    assert messages[2] == first[0]
    assert messages[5:7] == list(second)


def test_an_assistant_turn_with_no_reasoning_adds_no_reasoning_item():
    conversation = make_conversation()
    conversation.add_user("start", None)
    conversation.add_reply(ModelReply('{"kind": "continue"}', ()))

    messages = conversation.messages("state", JPEG)

    assert all(message.get("type") != "reasoning" for message in messages)


class HoldingTurn:
    role = "assistant"
    text = "Done"
    entered = threading.Event()
    release = threading.Event()

    @property
    def reasoning(self):
        HoldingTurn.entered.set()
        assert HoldingTurn.release.wait(5)
        return ()


def test_a_second_thread_cannot_add_a_turn_while_messages_are_read():
    conversation = make_conversation()
    conversation.add_user("Write a title", None)
    conversation._turns.append(HoldingTurn())
    HoldingTurn.entered.clear()
    HoldingTurn.release.clear()
    reader = threading.Thread(target=conversation.messages, args=("state", JPEG))
    writer = threading.Thread(target=conversation.add_user, args=("Stop", None))
    reader.start()
    assert HoldingTurn.entered.wait(5)
    writer.start()
    writer.join(0.2)
    blocked = writer.is_alive()
    HoldingTurn.release.set()
    reader.join(5)
    writer.join(5)

    assert blocked
    assert not writer.is_alive()
    assert conversation.version == 2


def test_repeated_compression_preserves_new_turns_and_corrections():
    conversation = Conversation("Plan", SCHEMA, compact_tokens=50, keep_turns=1)
    conversation.add_instruction(Instruction("a", "Paint red", None))
    conversation.add_reply(ModelReply("start", (), 51))
    assert conversation.pending_summary is None
    conversation.add_user("one more", None)
    conversation.add_reply(ModelReply("second", (), 50))
    assert conversation.pending_summary is None
    conversation.add_user("again", None)
    conversation.add_reply(ModelReply("third", (), 51))
    prefix = conversation.pending_summary
    assert prefix is not None
    assert [turn.text for turn in prefix] == ["Paint red", "start", "one more", "second"]
    conversation.add_instruction(Instruction("b", "Paint blue", None, "a"))
    version = conversation.version
    conversation.compress(prefix, "Two red circles")
    assert conversation.version > version
    messages = conversation.messages("idle", JPEG)
    assert "Two red circles" in text_of(messages[1])
    assert text_of(messages[2]) == "again"
    assert text_of(messages[3]) == "third"
    assert "Paint blue" in text_of(messages[4])
    conversation.add_reply(ModelReply("blue", (), 52))
    prefix = conversation.pending_summary
    assert prefix is not None
    assert "Two red circles" in prefix[0].text
    conversation.compress(prefix, "Three circles")
    history = str(conversation.fork().messages("idle", JPEG))
    assert "Two red circles" not in history
    assert "Three circles" in history
    assert "Paint blue" in history
