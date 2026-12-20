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
TOSS_UP_RANGE = (0.40, 0.60)
DIVIDER = "; "

USAGE_EXAMPLES = [
    "Yes/no: is the sky blue",
    "Choice: -choice what should I eat tonight? | pizza | sushi | tacos",
    "Score: -score how spicy is a jalapeno",
    "Custom score: -score how rude is this: shut up already | polite | neutral | rude | very rude",
    "All modes: -all pineapple on pizza is great",
    "All modes with options: -all best pet for a small apartment | cat | fish | hamster",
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
    ("choice", "pick"): bool,
    ("score", "rate"): bool,
    ("all", "multi"): bool,
}

INSTRUCTIONS = {
    "yn": "Answer yes or no to the question or statement in the input.",
    "choice": "Which option best answers the question in the input?",
    "score": "Rate the input on the given scale, from lowest to highest.",
}


# --- helpers ---

def _val(obj, name, default=None):
    """Read a field from either an SDK object or a plain dict."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _pct(x) -> str:
    return f"{float(x) * 100:.0f}%"


def _short(label: str) -> str:
    return label if len(label) <= MAX_LABEL_LEN else label[:MAX_LABEL_LEN - 1] + "…"


def _dedupe(items: list[str]) -> list[str]:
    seen, out = set(), []
    for item in items:
        k = item.casefold()
        if k not in seen:
            seen.add(k)
            out.append(item)
    return out


def _label(name: str) -> str:
    return f"{name}: "


def _conf(ans) -> str:
    c = _val(ans, "confidence")
    return f"{DIVIDER}Confidence {_pct(c)}" if c is not None else ""


# --- question builders ---

def _q_yesno() -> dict:
    return {"type": "noul", "instructions": INSTRUCTIONS["yn"]}


def _q_choice(options: list[str]) -> tuple[dict, dict]:
    """Returns (question, key->label map). Uses safe generated keys and maps back to the user's text."""
    labels = {f"opt_{i + 1}": opt for i, opt in enumerate(options)}
    question = {
        "type": "choice",
        "instructions": INSTRUCTIONS["choice"],
        "criteria": {k: v for k, v in labels.items()},
    }
    return question, labels


def _q_score(levels: list[str]) -> dict:
    return {"type": "score", "instructions": INSTRUCTIONS["score"], "criteria": levels}


# --- answer formatters ---

def _fmt_yesno(ans) -> str:
    p = float(_val(ans, "noul", 0.5))
    if TOSS_UP_RANGE[0] < p < TOSS_UP_RANGE[1]:
        verdict = EMOJI["toss_up"]
    elif p >= 0.5:
        verdict = EMOJI["yes"]
    else:
        verdict = EMOJI["no"]
    return f"{verdict} ({_pct(p)} yes){_conf(ans)}"


def _fmt_choice(ans, labels: dict) -> str:
    key = _val(ans, "choice")
    probs = _val(ans, "probabilities", {}) or {}
    top = _short(labels.get(key, str(key)))
    top_p = probs.get(key)
    out = top + (f" ({_pct(top_p)})" if top_p is not None else "")

    others = sorted(
        ((k, p) for k, p in probs.items() if k != key),
        key=lambda kv: kv[1],
        reverse=True,
    )[:3]
    if others:
        out += f"{DIVIDER}Others: " + ", ".join(
            f"{_short(labels.get(k, str(k)))} {_pct(p)}" for k, p in others
        )
    return out + _conf(ans)


def _fmt_score(ans, levels: list[str]) -> str:
    score = float(_val(ans, "score", 0.0))
    top = len(levels) - 1
    idx = max(0, min(top, round(score)))
    bar = EMOJI["bar_filled"] * (idx + 1) + EMOJI["bar_empty"] * (top - idx)
    return f"{_short(levels[idx])} ({score:.1f}/{top}) {bar}{_conf(ans)}"


# --- command ---

def reply_with_decision(self, message):
    cmd = fetch_cmd_data(self, message, arg_types=ARG_TYPES)

    if not check_cooldown(cmd.state, cmd.nick, cmd.cooldown):
        return

    modes = [m for m in ("yn", "choice", "score", "all") if cmd.args.get(m)]
    if len(modes) > 1 and "all" not in modes:
        self.send_privmsg(cmd.channel, f"{cmd.username}, please use only one mode at a time.")
        return
    mode = "all" if "all" in modes else (modes[0] if modes else "yn")

    parts = [p.strip() for p in (cmd.params or "").split("|") if p.strip()]

    if not parts:
        m = f"{cmd.username}, Examples: " + DIVIDER.join(USAGE_EXAMPLES)
        send_chunks(self.send_privmsg, cmd.channel, m)
        return

    text = clean_str(cmd.params if mode == "yn" else parts[0])
    extras = parts[1:] if mode != "yn" else []

    questions = {}
    labels = {}
    levels = DEFAULT_LEVELS

    if mode in ("yn", "all"):
        questions["yn"] = _q_yesno()

    if mode == "choice" or (mode == "all" and extras):
        options = _dedupe(extras)[:MAX_OPTIONS]
        if len(options) < 2:
            self.send_privmsg(
                cmd.channel,
                f"{cmd.username}, give me at least 2 options separated by |. "
                f"e.g. -choice what to eat? | pizza | sushi",
            )
            return
        questions["choice"], labels = _q_choice(options)

    if mode in ("score", "all"):
        if mode == "score" and extras:
            levels = _dedupe(extras)[:MAX_OPTIONS]
            if len(levels) < 2:
                self.send_privmsg(
                    cmd.channel,
                    f"{cmd.username}, a score scale needs at least 2 levels (lowest first).",
                )
                return
        questions["score"] = _q_score(levels)

    try:
        answers = decisions_generate(text, questions, MODEL_NAME)
        if not answers:
            self.send_privmsg(cmd.channel, "Failed to get a decision. Please try again later.")
            return

        pieces = []
        for key in questions:
            ans = answers.get(key) if hasattr(answers, "get") else None
            if ans is None:
                raise ValueError(f"Missing answer for question '{key}'")
            if key == "yn":
                pieces.append((_label("Yes/No") if mode == "all" else "") + _fmt_yesno(ans))
            elif key == "choice":
                pieces.append((_label("Choice") if mode == "all" else "") + _fmt_choice(ans, labels))
            elif key == "score":
                pieces.append((_label("Score") if mode == "all" else "") + _fmt_score(ans, levels))

        reply = f"{cmd.username}, " + DIVIDER.join(pieces)
        send_chunks(self.send_privmsg, cmd.channel, reply)

    except Exception as e:
        log_err(e)
        self.send_privmsg(cmd.channel, "Failed to get a decision. Please try again later.")
        return
