from Utils.utils import (
    send_chunks,
    fetch_cmd_data,
    check_cooldown,
    clean_str,
    log_err,
    decisions_generate,
)

MODEL_NAME = "gemini-decision-2"

MAX_OPTIONS = 10
MAX_LABEL_LEN = 40
DEFAULT_LEVELS = ["Very Low", "Low", "Medium", "High", "Very High"]
TOSS_UP_RANGE = (0.45, 0.55)
DIVIDER = "; "
DELIMITER = "|"

USAGE_EXAMPLES = [
    "Yes/no: is the sky blue",
    f"Choice: what should I eat tonight? -choices pizza {DELIMITER} sushi {DELIMITER} tacos",
    "Score: how spicy is a jalapeno -score",
    f"Custom score: how rude is this: shut up already -levels polite {DELIMITER} neutral {DELIMITER} rude {DELIMITER} very rude",
    "All modes: pineapple on pizza is great -all",
    f"All modes with options: best pet for a small apartment -all -choices cat {DELIMITER} fish {DELIMITER} hamster",
]

EMOJI = {
    "yes": "Yes",
    "no": "No",
    "toss_up": "eShrug",
    "bar_filled": "🟧",
    "bar_empty": "⬜",
}

ARG_TYPES = {
    ("yn", "yesno", "bool"): bool,
    ("choices", "choice", "pick"): (list, DELIMITER),
    ("score", "rate"): bool,
    ("levels", "scale"): (list, DELIMITER),
    ("all", "multi"): bool,
}

TITLES = {"yn": "Yes/No", "choice": "Choice", "score": "Score"}

INSTRUCTIONS = {
    "yn": "Answer yes or no to the question or statement in the input.",
    "choice": "Which option best answers the question in the input?",
    "score": "Rate the input on the given scale, from lowest to highest.",
}


def _unique_items(items: list[str]) -> list[str]:
    unique = []
    seen = set()
    for item in items:
        if item.casefold() not in seen:
            seen.add(item.casefold())
            unique.append(item)
    return unique[:MAX_OPTIONS]


def _build_questions(mode: str, options: list[str], levels: list[str]) -> tuple[dict, dict]:
    questions = {}
    labels = {f"opt_{i + 1}": option for i, option in enumerate(options)}

    if mode in ("yn", "all"):
        questions["yn"] = {"type": "noul", "instructions": INSTRUCTIONS["yn"]}

    if options:
        questions["choice"] = {
            "type": "choice",
            "instructions": INSTRUCTIONS["choice"],
            "criteria": labels,
        }

    if mode in ("score", "all"):
        questions["score"] = {
            "type": "score",
            "instructions": INSTRUCTIONS["score"],
            "criteria": levels,
        }

    return questions, labels


def _format_answer(key: str, ans, labels: dict, levels: list[str]) -> str:
    conf = f"{DIVIDER}Confidence {ans.confidence:.0%}"

    if key == "yn":
        low, high = TOSS_UP_RANGE
        if low < ans.noul < high:
            verdict = EMOJI["toss_up"]
        elif ans.noul >= 0.5:
            verdict = EMOJI["yes"]
        else:
            verdict = EMOJI["no"]
        return f"{verdict} ({ans.noul:.0%} yes){conf}"

    if key == "choice":
        probs = ans.probabilities
        text = f"{labels[ans.choice][:MAX_LABEL_LEN]} ({probs[ans.choice]:.0%})"

        ranked = sorted(probs, key=probs.get, reverse=True)
        runners_up = [k for k in ranked if k != ans.choice][:3]
        if runners_up:
            names = [f"{labels[k][:MAX_LABEL_LEN]} {probs[k]:.0%}" for k in runners_up]
            text += f"{DIVIDER}Others: " + ", ".join(names)
        return text + conf

    last_level = len(levels) - 1
    level = min(max(round(ans.score), 0), last_level)
    filled = EMOJI["bar_filled"] * (level + 1)
    empty = EMOJI["bar_empty"] * (last_level - level)
    return f"{levels[level][:MAX_LABEL_LEN]} ({ans.score:.1f}/{last_level}) {filled}{empty}{conf}"


def reply_with_decision(self, message):
    cmd = fetch_cmd_data(self, message, arg_types=ARG_TYPES)

    if not check_cooldown(cmd.state, cmd.nick, cmd.cooldown):
        return

    if "all" in cmd.args:
        mode = "all"
    elif "choices" in cmd.args:
        mode = "choice"
    elif "score" in cmd.args or "levels" in cmd.args:
        mode = "score"
    else:
        mode = "yn"

    text = clean_str(cmd.params or "").strip(f" {DELIMITER}")

    if not text:
        m = f"{cmd.username}, Examples: " + DIVIDER.join(USAGE_EXAMPLES)
        send_chunks(self.send_privmsg, cmd.channel, m)
        return

    options = []
    if "choices" in cmd.args:
        options = _unique_items(cmd.args["choices"])
        if len(options) < 2:
            self.send_privmsg(
                cmd.channel,
                f"{cmd.username}, give me at least 2 options separated by {DELIMITER}. "
                f"e.g. what to eat? -choices pizza {DELIMITER} sushi",
            )
            return

    levels = DEFAULT_LEVELS
    if mode in ("score", "all") and "levels" in cmd.args:
        levels = _unique_items(cmd.args["levels"])
        if len(levels) < 2:
            self.send_privmsg(
                cmd.channel,
                f"{cmd.username}, a score scale needs at least 2 levels (lowest first).",
            )
            return

    questions, labels = _build_questions(mode, options, levels)

    try:
        answers = decisions_generate(text, questions, MODEL_NAME)
        if not answers:
            self.send_privmsg(cmd.channel, "Failed to get a decision. Please try again later.")
            return

        pieces = []
        for key in questions:
            piece = _format_answer(key, answers[key], labels, levels)
            if mode == "all":
                piece = f"{TITLES[key]}: {piece}"
            pieces.append(piece)

        reply = f"{cmd.username}, " + DIVIDER.join(pieces)
        send_chunks(self.send_privmsg, cmd.channel, reply)

    except Exception as e:
        log_err(e)
        self.send_privmsg(cmd.channel, "Failed to get a decision. Please try again later.")
        return
