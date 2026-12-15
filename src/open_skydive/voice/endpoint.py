import re
import uuid
from dataclasses import dataclass

from open_skydive.agent.conversation import AudioRange, Instruction
from open_skydive.settings import Timings
from open_skydive.voice.transcription import SpeechUpdate, Word

SENTENCE_ENDINGS = (".", "?", "!")
CORRECTION_MARKERS = (
    ("actually",),
    ("no", "wait"),
    ("wait",),
    ("i", "mean"),
    ("sorry",),
    ("instead",),
)
UNFINISHED_WORDS = frozenset(
    (
        "the",
        "a",
        "an",
        "to",
        "on",
        "in",
        "at",
        "of",
        "and",
        "or",
        "with",
        "for",
        "into",
        "my",
        "your",
        "under",
        "next",
        "then",
        "should",
        "would",
        "could",
        "say",
        "be",
        "is",
        "need",
        "want",
        "make",
        "add",
    )
)
SHORT_CORRECTION_MAX_WORDS = 2
HELD_NEWEST_WORDS = 1
MS_PER_S = 1000
CLAUSE_CONJUNCTIONS = frozenset({"and", "then"})
COMMAND_VERBS = frozenset(
    {
        "add",
        "align",
        "change",
        "choose",
        "click",
        "close",
        "color",
        "colour",
        "copy",
        "create",
        "delete",
        "double-click",
        "drag",
        "draw",
        "drop",
        "duplicate",
        "erase",
        "fill",
        "find",
        "go",
        "hide",
        "make",
        "move",
        "open",
        "paint",
        "paste",
        "pick",
        "place",
        "press",
        "put",
        "remove",
        "rename",
        "resize",
        "right-click",
        "rotate",
        "save",
        "scroll",
        "search",
        "select",
        "set",
        "show",
        "switch",
        "turn",
        "type",
        "undo",
        "write",
        "zoom",
    }
)
NOT_WORD_CHARACTERS = re.compile(r"[^\w'-]")


@dataclass
class SubmittedInstruction:
    instruction_id: str
    text: str
    prefix: str
    first: int
    end: int


class Utterance:
    def __init__(self, utterance_id: int, timings: Timings, *, permission_open: bool) -> None:
        self.prefix = ""
        self.active = False
        self._utterance_id = utterance_id
        self._timings = timings
        self._permission_open = permission_open
        self._unsettled: list[SubmittedInstruction] = []
        self._submitted_words = 0
        self._stable: tuple[Word, ...] = ()
        self._uncertain: tuple[Word, ...] = ()
        self._heard_s = 0.0
        self._silence_ms = 0
        self._speech_end_s = 0.0

    def read_update(self, update: SpeechUpdate) -> list[Instruction]:
        self._stable = update.stable
        self._uncertain = update.uncertain
        self._heard_s = update.heard_s
        if self._permission_open:
            return self._answer_permission() if update.final else []
        instructions = self._settle(final=update.final)
        instructions.extend(self._submit_boundaries())
        if update.final:
            instructions.extend(self._submit_remaining())
        else:
            instructions.extend(self._submit_at_pause())
        return instructions

    def read_pause(self, silence_ms: int, speech_end_ms: int) -> list[Instruction]:
        self._silence_ms = silence_ms
        self._speech_end_s = speech_end_ms / MS_PER_S
        if self._permission_open:
            return []
        return self._submit_at_pause()

    def _submit_at_pause(self) -> list[Instruction]:
        if not self._silence_ms or self._heard_s < self._speech_end_s:
            return []
        pending = self._pending_words()
        if not pending:
            return []
        threshold = self._choose_pause(pending)
        if threshold is None or self._silence_ms < threshold:
            return []
        return [self._submit(pending)]

    def _settle(self, *, final: bool) -> list[Instruction]:
        settled = [item for item in self._unsettled if final or item.end <= len(self._stable)]
        self._unsettled = [item for item in self._unsettled if item not in settled]
        revisions = []
        for item in settled:
            words = list(self._stable[item.first : item.end])
            if not is_filler(words) and normalize_text(join_words(words)) != normalize_text(
                item.text
            ):
                revisions.append(
                    Instruction(
                        instruction_id=new_instruction_id(),
                        text=f"{item.prefix} {join_words(words)}".strip(),
                        audio=self._range_of(words),
                        corrects=item.instruction_id,
                    )
                )
        return revisions

    def _submit_boundaries(self) -> list[Instruction]:
        instructions = []
        while True:
            pending = list(self._stable[self._submitted_words :])
            count = find_boundary(pending)
            if count is None:
                return instructions
            words = pending[:count]
            if is_filler(words):
                self._submitted_words += count
            else:
                instructions.append(self._submit(words))

    def _submit_remaining(self) -> list[Instruction]:
        pending = self._pending_words()
        return [self._submit(pending)] if pending and not incomplete(pending) else []

    def _choose_pause(self, pending: list[Word]) -> int | None:
        last = pending[-1].text
        lead = count_leading_markers(pending)
        if incomplete(pending):
            return None
        if last.endswith(","):
            return self._timings.uncertain_pause_ms
        if self._is_short_correction(pending, lead):
            return self._timings.correction_pause_ms
        if self._count_pending_uncertain() > HELD_NEWEST_WORDS:
            return self._timings.uncertain_pause_ms
        return self._timings.complete_pause_ms

    def _is_short_correction(self, pending: list[Word], lead: int) -> bool:
        if lead:
            return True
        return (self.active or self._submitted_words > 0) and len(
            pending
        ) <= SHORT_CORRECTION_MAX_WORDS

    def _answer_permission(self) -> list[Instruction]:
        words = [word for word in (*self._stable, *self._uncertain) if normalize(word.text)]
        if is_filler(words):
            return []
        return [Instruction(new_instruction_id(), join_words(words), self._range_of(words))]

    @property
    def pending_stable_text(self) -> str:
        return join_words(list(self._stable[self._submitted_words :]))

    def unfinished(self) -> str:
        if self._permission_open:
            return self.prefix
        words = self._pending_words()
        if is_filler(words):
            return self.prefix
        return f"{self.prefix} {join_words(words)}".strip()

    def _pending_words(self) -> list[Word]:
        return [*self._stable, *self._uncertain][self._submitted_words :]

    def _count_pending_uncertain(self) -> int:
        return len(self._uncertain) - max(0, self._submitted_words - len(self._stable))

    def _submit(self, words: list[Word]) -> Instruction:
        prefix, self.prefix = self.prefix, ""
        text = f"{prefix} {join_words(words)}".strip()
        instruction_id = new_instruction_id()
        first = self._submitted_words
        self._submitted_words += len(words)
        if self._submitted_words > len(self._stable):
            self._unsettled.append(
                SubmittedInstruction(
                    instruction_id, join_words(words), prefix, first, self._submitted_words
                )
            )
        return Instruction(instruction_id, text, self._range_of(words))

    def _range_of(self, words: list[Word]) -> AudioRange:
        return AudioRange(self._utterance_id, words[0].start_s, words[-1].end_s)


class Endpoint:
    def __init__(self, timings: Timings) -> None:
        self._timings = timings
        self.fragment = ""
        self._utterances: dict[int, Utterance] = {}

    def begin(self, utterance_id: int, *, permission_open: bool, active: bool = False) -> None:
        if utterance_id in self._utterances:
            raise ValueError(f"utterance {utterance_id} already began")
        self._utterances[utterance_id] = Utterance(
            utterance_id, self._timings, permission_open=permission_open
        )

        self._utterances[utterance_id].active = active

    def update(self, update: SpeechUpdate) -> list[Instruction]:
        utterance = self._require(update.utterance_id)
        if self.fragment:
            utterance.prefix, self.fragment = self.fragment, ""
        instructions = utterance.read_update(update)
        if update.final:
            self.fragment = utterance.unfinished()
            del self._utterances[update.utterance_id]
        return instructions

    def pause(self, utterance_id: int, silence_ms: int, *, speech_end_ms: int) -> list[Instruction]:
        return self._require(utterance_id).read_pause(silence_ms, speech_end_ms)

    def pending(self, utterance_id: int) -> str:
        return self._require(utterance_id).pending_stable_text

    def complete_fragment(self, text: str) -> str:
        prefix, self.fragment = self.fragment, ""
        return f"{prefix} {text}".strip()

    def drop(self, utterance_id: int) -> None:
        self._require(utterance_id)
        del self._utterances[utterance_id]

    def discard(self) -> None:
        self.fragment = ""
        self._utterances.clear()

    def _require(self, utterance_id: int) -> Utterance:
        utterance = self._utterances.get(utterance_id)
        if utterance is None:
            raise ValueError(f"utterance {utterance_id} did not begin or already ended")
        return utterance


def is_filler(words: list[Word]) -> bool:
    return all(
        normalize(word.text) in {"", "um", "uh", "erm", "umm", "uhh", "hmm"} for word in words
    )


def incomplete(words: list[Word]) -> bool:
    if is_filler(words) or count_leading_markers(words) == len(words):
        return True
    spoken = normalize_text(join_words(words))
    if re.fullmatch(
        r"(?:and )?(?:the )?(?:first|second|last|next|other|left|right) one|i|it|they", spoken
    ):
        return True
    if re.search(r"\bmake (?:the )?\w+ one$", spoken):
        return True
    return normalize(words[-1].text) in UNFINISHED_WORDS or spoken.endswith(
        ("make it", "make them")
    )


def find_boundary(words: list[Word]) -> int | None:
    lead = count_leading_markers(words)
    for index, word in enumerate(words):
        if index > lead and (match_marker(words, index) or starts_command(words, index)):
            if not incomplete(words[:index]):
                return index
        if index >= lead and word.text.endswith(SENTENCE_ENDINGS):
            if is_filler(words[: index + 1]) or not incomplete(words[: index + 1]):
                return index + 1
    return None


def starts_command(words: list[Word], index: int) -> bool:
    if not words[index - 1].text.endswith(","):
        return False
    spoken = [normalize(word.text) for word in words[index:]]
    while spoken and spoken[0] in CLAUSE_CONJUNCTIONS:
        spoken.pop(0)
    return bool(spoken) and spoken[0] in COMMAND_VERBS


def count_leading_markers(words: list[Word]) -> int:
    index = 0
    while length := match_marker(words, index):
        index += length
    return index


def match_marker(words: list[Word], index: int) -> int:
    spoken = tuple(normalize(word.text) for word in words[index:])
    for marker in CORRECTION_MARKERS:
        if spoken[: len(marker)] == marker:
            return len(marker)
    return 0


def normalize(text: str) -> str:
    return NOT_WORD_CHARACTERS.sub("", text.lower().replace("’", "'"))


def normalize_text(text: str) -> str:
    return " ".join(filter(None, (normalize(word) for word in text.split())))


def join_words(words: list[Word]) -> str:
    return " ".join(word.text for word in words).rstrip(",")


def new_instruction_id() -> str:
    return uuid.uuid4().hex
