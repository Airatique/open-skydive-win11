import re
import uuid

from open_skydive.agent.conversation import AudioRange, Instruction
from open_skydive.voice.transcription import SpeechUpdate, Word

SENTENCE_ENDINGS = (".", "?", "!")
CORRECTION_MARKERS = (
    ("actually",),
    ("no", "wait"),
    ("wait",),
    ("i", "mean"),
    ("sorry",),
    ("instead",),
    ("нет", "точнее"),
    ("я", "имею", "в", "виду"),
    ("точнее",),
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
        "в",
        "во",
        "на",
        "под",
        "над",
        "из",
        "для",
        "между",
        "через",
        "или",
        "чтобы",
        "затем",
    )
)
NOT_WORD_CHARACTERS = re.compile(r"[^\w'-]")


class Utterance:
    def __init__(self, utterance_id: int, *, permission_open: bool) -> None:
        self.prefix = ""
        self._utterance_id = utterance_id
        self._permission_open = permission_open
        self._submitted_words = 0
        self._stable: tuple[Word, ...] = ()
        self._uncertain: tuple[Word, ...] = ()

    def read_update(self, update: SpeechUpdate) -> list[Instruction]:
        self._stable = update.stable
        self._uncertain = update.uncertain
        if self._permission_open:
            return self._answer_permission() if update.final else []
        instructions = self._submit_sentences()
        if update.final:
            instructions.extend(self._submit_remaining())
        return instructions

    def _submit_sentences(self) -> list[Instruction]:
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

    def _submit(self, words: list[Word]) -> Instruction:
        prefix, self.prefix = self.prefix, ""
        self._submitted_words += len(words)
        return Instruction(
            new_instruction_id(), f"{prefix} {join_words(words)}".strip(), self._range_of(words)
        )

    def _range_of(self, words: list[Word]) -> AudioRange:
        return AudioRange(self._utterance_id, words[0].start_s, words[-1].end_s)


class Endpoint:
    def __init__(self) -> None:
        self.fragment = ""
        self._utterances: dict[int, Utterance] = {}

    def begin(self, utterance_id: int, *, permission_open: bool) -> None:
        if utterance_id in self._utterances:
            raise ValueError(f"utterance {utterance_id} already began")
        self._utterances[utterance_id] = Utterance(utterance_id, permission_open=permission_open)

    def update(self, update: SpeechUpdate) -> list[Instruction]:
        utterance = self._require(update.utterance_id)
        if self.fragment:
            utterance.prefix, self.fragment = self.fragment, ""
        instructions = utterance.read_update(update)
        if update.final:
            self.fragment = utterance.unfinished()
            del self._utterances[update.utterance_id]
        return instructions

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
    fillers = {"", "um", "uh", "erm", "umm", "uhh", "hmm", "эм", "э-э", "эээ", "хм"}
    return all(normalize(word.text) in fillers for word in words)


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
        if index >= lead and word.text.endswith(SENTENCE_ENDINGS):
            if is_filler(words[: index + 1]) or not incomplete(words[: index + 1]):
                return index + 1
    return None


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
