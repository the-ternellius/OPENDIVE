"""Is this utterance for OpenPeeP or for someone else (a stream chat, a call, a colleague)?

Skydive hears raw audio and decides inside the model. OPENDIVE hears a transcript, so it decides in two layers:
1. here, instantly: the assistant's name (persona.py; Peep unless the user picked another) means "for me"; talking to
   "chat", "guys", "ребята" means "not for me";
   a lone filler word is noise; "stop" is always for me.
2. in the planner, at no extra cost: its first line may be {"ignore": ...} (see prompts.py), using the conversation
   so far, the screen and how long ago OPENDIVE last spoke.
"""

from __future__ import annotations

import re
from enum import Enum

_PROJECT = ["open ?peep", "опен ?пип", "опендайв", "опен дайв", "open ?dive", "оупендайв"]  # the project, then its old name
_PEEP = ["peep", "pip", "пип"]  # how recognizers write the default name, Peep (it was Pip before)
NAMES = r"(?:" + "|".join(_PEEP + _PROJECT) + ")"


def set_name(name: str) -> None:
    """Call the assistant `name`: it, as written, means "for me" (the planner also knows its spellings)."""
    global NAMES
    own = re.escape(" ".join(name.lower().split()))
    forms = ([own] if own else []) + (_PEEP if own in _PEEP or not own else [])
    NAMES = r"(?:" + "|".join(dict.fromkeys(forms + _PROJECT)) + ")"
AUDIENCE = (
    r"(?:chat|chatters|guys|you guys|everyone|everybody|folks|y'?all|viewers|ladies and gentlemen|"
    r"чат|чатик|ребята|ребзя|пацаны|народ|друзья|люди|зрители|подписчики|все)"
)
STOP = r"(?:stop|cancel|wait|hold on|pause|стоп|стой|отмена|отмени|подожди|погоди|хватит|остановись)"
FILLERS = {
    "ok", "okay", "yeah", "yes", "no", "hmm", "uh", "um", "oh", "wow", "nice", "lol", "right", "so", "well",
    "ага", "угу", "да", "нет", "ну", "так", "ок", "окей", "хм", "блин", "вау", "класс", "ясно", "понятно",
}  # fmt: skip


class Verdict(str, Enum):
    FOR_ME = "for_me"  # run it now (may interrupt the running task)
    STOP = "stop"  # stop the running task
    NOT_FOR_ME = "not_for_me"  # drop it silently
    ASK_PLANNER = "ask_planner"  # let the planner decide with full context


def judge(text: str) -> Verdict:
    low = " ".join(text.lower().split()).strip(" .,!?")
    if not low:
        return Verdict.NOT_FOR_ME
    if re.fullmatch(rf"(?:{NAMES}[, ]*)?{STOP}(?: it| this| that| please| пожалуйста)?", low):
        return Verdict.STOP
    if re.search(rf"\b{NAMES}\b", low):
        return Verdict.FOR_ME
    if re.match(rf"(?:(?:yeah|ok|okay|so|and|ну|так|да|окей|ладно)[, ]+)*{AUDIENCE}\b", low) or re.search(
        rf"\b(?:do|did|can|would|will|are|have) {AUDIENCE}\b|\b{AUDIENCE},? (?:do|what|should|want|хотите|как|что|давайте)\b",
        low,
    ) or re.search(rf"\b{AUDIENCE}$", low):  # "... check out only up, guys?"
        return Verdict.NOT_FOR_ME
    words = re.findall(r"\w+", low)
    if len(words) <= 2 and all(word in FILLERS for word in words):
        return Verdict.NOT_FOR_ME
    return Verdict.ASK_PLANNER


def strip_name(text: str) -> str:
    """'Peep, open Safari' -> 'open Safari'."""
    return re.sub(rf"^\s*(?:hey |эй |ok |окей )?{NAMES}[,:!\s]+", "", text, flags=re.IGNORECASE).strip() or text
