import base64
import json
import threading
from dataclasses import dataclass
from typing import Literal

from open_skydive.agent.model import ModelReply

Role = Literal["user", "assistant"]


@dataclass(frozen=True)
class AudioRange:
    utterance_id: int
    start_s: float
    end_s: float


@dataclass(frozen=True)
class Instruction:
    instruction_id: str
    text: str
    audio: AudioRange | None
    corrects: str | None = None


@dataclass(frozen=True)
class Turn:
    role: Role
    text: str
    reasoning: tuple[dict, ...] = ()


class Conversation:
    def __init__(
        self, prompt: str, schema: dict, *, compact_tokens: int | None = None, keep_turns: int = 1
    ) -> None:
        self._system = f"{prompt}\n\nReply schema:\n{json.dumps(schema, separators=(',', ':'))}"
        self.pending_summary: tuple[Turn, ...] | None = None
        self._compact_tokens = compact_tokens
        self._keep_turns = keep_turns
        self._turns: list[Turn] = []
        self._shown_state: str | None = None
        self._instruction_texts: dict[str, str] = {}
        self._version = 0
        self._lock = threading.RLock()

    @property
    def version(self) -> int:
        return self._version

    def fork(self) -> "Conversation":
        copy = Conversation.__new__(Conversation)
        copy._lock = threading.RLock()
        with self._lock:
            copy.pending_summary = None
            copy._compact_tokens = self._compact_tokens
            copy._keep_turns = self._keep_turns
            copy._system = self._system
            copy._turns = list(self._turns)
            copy._shown_state = self._shown_state
            copy._instruction_texts = dict(self._instruction_texts)
            copy._version = self._version
        return copy

    def add_instruction(self, instruction: Instruction) -> None:
        with self._lock:
            self._require_new(instruction)
            if instruction.corrects is None:
                self.add_user(instruction.text, None)
            else:
                self._add_correction(instruction)
            self._instruction_texts[instruction.instruction_id] = instruction.text

    def add_answer(self, instruction: Instruction, question_id: str) -> None:
        with self._lock:
            self._require_new(instruction)
            if instruction.corrects is not None:
                raise ValueError(
                    f"the revision {instruction.instruction_id} cannot answer a question"
                )
            self.add_user(instruction.text, question_id)
            self._instruction_texts[instruction.instruction_id] = instruction.text

    def _require_new(self, instruction: Instruction) -> None:
        if instruction.instruction_id in self._instruction_texts:
            raise ValueError(f"instruction {instruction.instruction_id} was already added")
        require_text(instruction.text, "text")

    def _add_correction(self, instruction: Instruction) -> None:
        if instruction.corrects not in self._instruction_texts:
            raise ValueError(f"instruction {instruction.corrects} was never added")
        old_text = self._instruction_texts[instruction.corrects]
        self._instruction_texts[instruction.corrects] = instruction.text
        self._turns.append(
            Turn(
                "user",
                "Correction of a misheard instruction: "
                f'I said "{instruction.text}", not "{old_text}".',
            )
        )
        self._version += 1

    def add_user(self, text: str, question_id: str | None) -> None:
        with self._lock:
            require_text(text, "text")
            if question_id is None:
                self._turns.append(Turn("user", text))
            else:
                require_text(question_id, "question_id")
                self._turns.append(Turn("user", f"Answer to your question: {text}"))
            self._version += 1

    def add_reply(self, reply: ModelReply) -> None:
        with self._lock:
            require_text(reply.text, "text")
            self._keep_shown_state()
            self._turns.append(Turn("assistant", reply.text, reply.reasoning))
            self._version += 1

            self.pending_summary = None
            if (
                self._compact_tokens is None
                or reply.input_tokens is None
                or reply.input_tokens <= self._compact_tokens
            ):
                return
            remaining = self._keep_turns
            for index in reversed(range(len(self._turns))):
                if self._turns[index].role == "assistant":
                    if not remaining:
                        self.pending_summary = tuple(self._turns[: index + 1])
                        return
                    remaining -= 1

    def compress(self, prefix: tuple[Turn, ...], summary: str) -> None:
        require_text(summary, "summary")
        with self._lock:
            if not prefix or tuple(self._turns[: len(prefix)]) != prefix:
                raise ValueError("The conversation changed during compression")
            self.pending_summary = None
            self._turns[: len(prefix)] = [
                Turn("user", f"Summary of earlier turns, for context only:\n{summary}")
            ]
            self._version += 1

    def messages(self, state: str, jpeg: bytes) -> list[dict]:
        with self._lock:
            if not jpeg:
                raise ValueError("jpeg must not be empty")
            self._shown_state = state
            messages = [{"role": "system", "content": self._system}]
            for turn in self._turns:
                messages.extend(turn.reasoning)
                messages.append({"role": turn.role, "content": turn.text})
            if messages[-1]["role"] == "user":
                last_text = messages.pop()["content"]
                current_text = f"{last_text}\n\n{state}"
            else:
                current_text = state
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": current_text},
                        {"type": "input_image", "image_url": jpeg_data_url(jpeg)},
                    ],
                }
            )
            return messages

    def _keep_shown_state(self) -> None:
        if self._shown_state is None:
            return
        if self._turns and self._turns[-1].role == "user":
            last = self._turns.pop()
            self._turns.append(Turn("user", f"{last.text}\n\n{self._shown_state}"))
        else:
            self._turns.append(Turn("user", self._shown_state))
        self._shown_state = None


def require_text(value: str, name: str) -> None:
    if not value.strip():
        raise ValueError(f"{name} must not be blank")


def jpeg_data_url(jpeg: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
