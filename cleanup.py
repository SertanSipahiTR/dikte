"""Who rewrites the transcript once it has been heard.

Normally a small model on OpenRouter: one request, a second, a few tenths of a
cent. A machine with Claude Code, Codex or Antigravity on it is already paying for a model
though, and the subscription that answers "put that in my calendar on Thursday"
can just as well take the "eee"s out of a sentence. No second key, no second
bill. It costs seconds rather than one, because a CLI opens a whole session to
do it, which is the trade.

Whoever does it, the job is the same one: no tools, no files, no memory of the
last dictation. There is nothing here to look up and nothing to carry over, and
a transcript is text from a microphone rather than an instruction, so the less
the agent can reach while it reads one, the better.
"""

import collections
import os
import re
import shutil
import subprocess
import sys
import tempfile

import api
import assistant
import figures
import ggml
import spawn
from i18n import t

class CleanupError(api.ApiError):
    """What a CLI could not do.

    An ApiError because to the chain a cleanup that failed is a cleanup that
    failed, whichever way it was run, and every caller already catches one and
    keeps the raw transcript.
    """


def provider(conf):
    chosen = conf["cleanup_provider"]
    return chosen if chosen in CLEANERS else "openrouter"


def executable(name):
    """The CLI a provider runs, or "" when it needs none."""
    return CLEANERS[name].executable if name in CLEANERS else ""


def model(conf):
    """Which model does the cleaning, for the history and the settings window.

    Where the row has a fallback, the setting is a choice that may be left
    blank: Claude's small model then, and for Codex only the name of the
    thing that did it, since it is left on whatever it is set to unless a
    model is typed in.
    """
    who = CLEANERS[provider(conf)]
    chosen = conf[who.model]
    return (chosen.strip() or who.fallback) if who.fallback else chosen


# --- the words for the marks ---------------------------------------------
#
# Whoever dictates for a living says "nokta" and "comma" the way they would
# press the key, and a second of model time and a fraction of a cent is a
# high price for the words to keep being words. This is the local pass that
# swaps them: no call, no latency, done before any model sees the transcript.
# Exact words only, in any case. Turkish suffixes are out of scope on
# purpose — deciding where a spoken word ends and a suffix begins is the
# transcriber's job, not a regex's — so "noktalamadı" stays "noktalamadı"
# and only a whole "nokta" becomes a period.
#
# Two tables, one per language, and the dictation's speech language decides
# which one is heard: a Turkish dictation hears only the Turkish words, an
# English one only the English words, and a language nobody listed (empty,
# "auto") hears both. A word of the wrong language is spared — "period" in a
# Turkish dictation is a word somebody said, not a mark they asked for.
#
# The words for the dash, and the English word for the colon, are left out
# of both tables on purpose: each is also an ordinary word in a sentence
# ("the tire was flat", "a dash of salt", "colon cancer"), and a pass this
# blind cannot tell the two apart. "nokta", "period" and "comma" are
# ordinary words too — every dictation tool swaps them regardless, and that
# trade is accepted. An extra line in the config can bring any of them back.

SPOKEN_PUNCTUATION_TR = {
    "nokta": ".",
    "virgül": ",",
    "soru işareti": "?",
    "ünlem": "!",
    "iki nokta": ":",
    "noktalı virgül": ";",
    "açık parantez": "(",
    "kapat parantezi": ")",
    "yeni satır": "\n",
    "yeni paragraf": "\n\n",
}

SPOKEN_PUNCTUATION_EN = {
    "period": ".",
    "comma": ",",
    "question mark": "?",
    "exclamation mark": "!",
    "semicolon": ";",
    "open parenthesis": "(",
    "close parenthesis": ")",
    "new line": "\n",
    "new paragraph": "\n\n",
}


def _spoken_table(language):
    """The word table a dictation transcribed as `language` is heard in."""
    code = (language or "").lower()
    if code.startswith("tr"):
        return dict(SPOKEN_PUNCTUATION_TR)
    if code.startswith("en"):
        return dict(SPOKEN_PUNCTUATION_EN)
    # Neither, or nothing said: Turkish is the primary language, and the
    # English words that survive the pruning above are safe to hear too.
    return {**SPOKEN_PUNCTUATION_TR, **SPOKEN_PUNCTUATION_EN}

# How a replacement is spaced. Everything attaches to the word before it,
# except an opening parenthesis, which belongs to what follows it, and the
# dash, which keeps a space on each side the way Turkish sets it.
_OPENS = frozenset("(")
_SPACED = frozenset("—")
_BREAKS = frozenset(("\n", "\n\n"))
# The space a spoken word sits in: horizontal whitespace, never a newline,
# which the mark has no business eating.
_GAP = r"[^\S\n]*"


def _fold(word):
    """`word` as the table spells it, whatever case it arrives in.

    casefold() leaves the capital dotted İ as an i followed by a combining
    dot, which equals nothing in the table; only that dot is dropped, so the
    ü in "virgül" keeps its own.
    """
    return word.casefold().replace("\u0307", "")


def _extra_rules(extra):
    """The word=replacement lines `extra` holds, folded as table keys.

    A line with no "=" or no word is ignored rather than guessed at, and the
    first "=" is the one that splits, so a replacement may contain one. The
    rules add to the fixed table and override it: same spoken word, your
    replacement.
    """
    rules = {}
    for line in (extra or "").splitlines():
        word, equals, replacement = line.partition("=")
        if not equals:
            continue
        word = _fold(word.strip())
        if word:
            rules[word] = replacement.strip()
    return rules


def spoken_punctuation(text, extra="", language=""):
    """The transcript with every word for a punctuation mark swapped for it.

    Which words those are follows `language`, the dictation's speech
    language: "tr" hears the Turkish words only, "en" the English ones, and
    anything else (empty, "auto", a code nobody listed) hears both tables.
    Whole words only, any case: a word inside a larger word is left alone.
    A mark attaches to the word before it and keeps one space after itself
    where text follows; "yeni satır" and "new paragraph" leave a line break
    and a blank line, with whatever whitespace followed them folded in.
    `extra` is word=replacement lines of your own, parsed defensively:
    malformed lines are ignored, and the lines add to and override whichever
    table the language chose.
    """
    table = _spoken_table(language)
    table.update(_extra_rules(extra))
    if not text:
        return text

    # Longest first, so "iki nokta" is replaced before its "nokta" part can
    # be taken for the period on its own.
    spoken = sorted(table.items(), key=lambda pair: len(pair[0]),
                    reverse=True)

    def pattern(word, tail):
        # The word as a whole word, in any case. The re module's folding
        # pairs i with İ but not ı with I, so the properly capitalised
        # Turkish form (i to İ, then upper, which takes ı to I) is tried
        # alongside the lowercase one; between them they cover every mixed
        # casing.
        forms = "|".join(re.escape(form) for form in
                         {word, word.replace("i", "İ").upper()})
        return re.compile(
            rf"(?P<pre>{_GAP})\b(?:{forms})\b(?P<post>{tail})",
            re.IGNORECASE,
        )

    def attach(match, mark):
        after = " " if (match.group("post")
                        and match.end() < len(match.string)) else ""
        return mark + after

    def open_(match, mark):
        return (" " if match.group("pre") else "") + mark

    def both_sides(match, mark):
        before = " " if match.group("pre") else ""
        after = " " if (match.group("post")
                        and match.end() < len(match.string)) else ""
        return before + mark + after

    def line_break(match, mark):
        return mark

    # One pass per spacing rule, each over the text the last one left.
    for wanted, tail, replace in (
        # Everything but the three special spacings attaches to what precedes.
        (frozenset(table.values()) - _OPENS - _SPACED - _BREAKS, _GAP, attach),
        (_OPENS, _GAP, open_),
        (_SPACED, _GAP, both_sides),
        # A line command swallows the whitespace after it, so the next
        # line starts clean rather than behind the spaces that were there.
        (_BREAKS, r"\s*", line_break),
    ):
        for word, mark in spoken:
            if mark in wanted:
                text = pattern(word, tail).sub(
                    lambda match, mark=mark, replace=replace: replace(match, mark),
                    text)
    return text


def run(text, conf, system_prompt, timeout=180, aborter=None):
    """Hand the transcript to whoever is set to clean it up.

    `aborter` is only of use to the ones that answer over HTTP; a CLI is stopped
    between blocks instead, which is close enough when a block is seconds.
    """
    return CLEANERS[provider(conf)].run(text, conf, system_prompt, timeout,
                                        aborter)


def checked(text, conf, system_prompt, timeout=180, aborter=None, heard=None):
    """run(), and the transcript back as it came when the cleanup changed a
    figure in it: (text, the figures it changed - see figures.changed).

    `heard` is the transcript before the local pass, when there was one: its
    "virgül" is still a word there, where the decimal point it was said as
    can be read, and not a comma between two numbers.

    For a cleanup of a transcript only. The minutes summarise, and leave
    figures out by design.
    """
    cleaned = run(text, conf, system_prompt, timeout=timeout, aborter=aborter)
    try:
        moved = figures.changed(text if heard is None else heard, cleaned)
    except Exception as exc:  # noqa: BLE001 - a safeguard must not cost the cleanup
        print(f"dikte: the figure check failed ({type(exc).__name__}: {exc}); "
              "kept the cleanup", file=sys.stderr)
        moved = []
    return (text, moved) if moved else (cleaned, [])


def _openrouter(text, conf, system_prompt, timeout, aborter=None):
    return api.cleanup(
        text, conf.openrouter_key(), conf["cleanup_model"], system_prompt,
        reasoning=conf["cleanup_reasoning"],
        base_url=conf["openrouter_base_url"], timeout=timeout,
        aborter=aborter,
    )


def _google(text, conf, system_prompt, timeout, aborter=None):
    return api.cleanup(
        text, conf.google_key(), conf["cleanup_google_model"],
        system_prompt, timeout=timeout, provider="google",
        service="Google AI Studio", base_url=conf["google_base_url"],
        aborter=aborter,
    )


def _zai(text, conf, system_prompt, timeout, aborter=None):
    return api.cleanup(
        text, conf.zai_key(), conf["cleanup_zai_model"],
        system_prompt, base_url=conf["zai_base_url"], timeout=timeout,
        provider="zai", service="Z.ai", aborter=aborter,
    )


def _local(text, conf, system_prompt, timeout, aborter=None):
    """llama.cpp, on this machine, answering the request OpenRouter answers.

    No key and no bill, and the address does not exist until the server is up,
    which is what starting it here is for. The timeout is the hosted one raised:
    the only thing being spent is time.
    """
    service = t("Local model")
    settings = conf.local_llm_settings()
    try:
        # Held for the length of the request, so the idle unload does not
        # take the model away from a block still being cleaned up.
        with ggml.llm.busy(aborter=aborter, settings=settings):
            return api.cleanup(
                text, "", conf["local_llm_model"], system_prompt,
                reasoning=conf["local_llm_reasoning"],
                base_url=api.serving(ggml.llm),
                timeout=max(timeout, api.LOCAL_TIMEOUT),
                provider="local-llm", service=service, aborter=aborter,
                # The ceiling is held below the context the server was
                # started with; above that the context is what stops it.
                context=settings["context"],
            )
    except api.ApiError as exc:
        # A server that died mid-request would otherwise report only that the
        # connection dropped, when the reason is in its own output.
        raise api.local_failure(service, ggml.llm, exc) from None


def _wrap(text):
    """The same fence the OpenRouter call puts around it: this is the material,
    not the instruction, however much of it reads like one."""
    return api.fence(text)


# --- Claude Code ----------------------------------------------------------

def _claude(text, conf, system_prompt, timeout, aborter=None):
    # The transcript on stdin and the rules by file, for the reason
    # assistant.prompt_file gives: neither survives a .cmd shim as an argument.
    with assistant.prompt_file(system_prompt) as rules:
        cmd = [
            "claude", "-p",
            # --system-prompt rather than --append-system-prompt: the cleanup
            # rules are the whole job, and Claude Code's own instructions are
            # about working on a codebase.
            "--system-prompt-file", rules,
            "--model", model(conf),
            "--output-format", "text",
            "--tools", "",                                    # nothing to run
            "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
            "--no-session-persistence",                       # nothing to resume
        ]
        effort = assistant.CLAUDE_EFFORT.get(conf["cleanup_reasoning"], "")
        if effort:
            cmd += ["--effort", effort]

        answer = _output(cmd, timeout, "Claude", _wrap(text))
    if not answer:
        raise CleanupError(t("{service} answered with nothing.", service="Claude"))
    return answer


# --- Codex ----------------------------------------------------------------

def _codex(text, conf, system_prompt, timeout, aborter=None):
    # Codex takes no system prompt of its own, so the rules ride in front of the
    # transcript, kept apart from it so the two are not read as one.
    body = f"{system_prompt}\n\n---\n\n{_wrap(text)}"
    cmd = [
        "codex", "exec",
        "--sandbox", "read-only",          # it has no reason to touch the disk
        "--skip-git-repo-check",
        "--ephemeral",                     # nothing to resume
        "--color", "never",
        "-c", 'approval_policy="never"',   # there is nobody here to approve
    ]
    if conf["cleanup_codex_model"].strip():
        cmd += ["-m", conf["cleanup_codex_model"].strip()]
    effort = assistant.CODEX_EFFORT.get(conf["cleanup_reasoning"], "")
    if effort:
        cmd += ["-c", f'model_reasoning_effort="{effort}"']

    # `codex exec` prints a header, its thinking and a token count around the
    # answer; the file it writes on the way out is the answer on its own.
    handle, last_message = tempfile.mkstemp(prefix="dikte-cleanup-", suffix=".txt")
    os.close(handle)
    cmd += ["-o", last_message, "-"]        # `-`: the body comes on stdin
    try:
        _output(cmd, timeout, "Codex", body)
        answer = _read(last_message)
    finally:
        try:
            os.unlink(last_message)
        except OSError:
            pass

    if not answer:
        raise CleanupError(t("{service} answered with nothing.", service="Codex"))
    return answer


# --- Antigravity ----------------------------------------------------------

def _agy(text, conf, system_prompt, timeout, aborter=None):
    # Antigravity takes no system prompt of its own either, so the rules ride in
    # front of the transcript, kept apart from it so the two are not read as
    # one. On the command line when agy is a program of its own; a .cmd shim
    # is sent the body on stdin instead, where cmd.exe cannot read a quote and
    # an ampersand in it as a command of the user's own.
    body = f"{system_prompt}\n\n---\n\n{_wrap(text)}"
    arguments, stdin = assistant.agy_input(body)
    cmd = [
        "agy", *arguments,
        "--output-format", "text",       # the answer, and nothing around it
        # Left to itself agy picks up whichever project it was last in and works
        # in that project's directory rather than this one. A dictation belongs
        # to no project, so each one starts on a project of its own.
        "--new-project",
        # A transcript that happens to begin with a slash is still a transcript.
        "--disable-slash-commands",
        # agy gives up after five minutes of its own accord, which would have it
        # killed from outside rather than answering.
        "--print-timeout", f"{timeout}s",
    ]
    if conf["cleanup_agy_model"].strip():
        cmd += ["--model", conf["cleanup_agy_model"].strip()]
    effort = assistant.AGY_EFFORT.get(conf["cleanup_reasoning"], "")
    if effort:
        # agy's own model ids carry the effort in their suffix, so this only
        # matters for the ones that do not, and for a model typed in by hand.
        cmd += ["--effort", effort]

    answer = _output(cmd, timeout, "Antigravity", stdin)
    if not answer:
        raise CleanupError(t("{service} answered with nothing.",
                             service="Antigravity"))
    return answer


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return ""


# --- running a CLI --------------------------------------------------------

def _run(cmd, cwd, input, timeout):
    """subprocess.run, with the whole tree ended when the clock runs out.

    run() kills the process it started and no more, and that is a shim -
    npm's .cmd, a script - whose program went on working, and went on
    holding the pipes, so the timeout came back only when the program
    chose to end.
    """
    proc = subprocess.Popen(
        cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
        creationflags=spawn.NO_WINDOW, **assistant.GROUPED,
    )
    try:
        out, err = proc.communicate(input, timeout=timeout)
    except subprocess.TimeoutExpired:
        assistant.kill_tree(proc)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                stream.close()
            except OSError:
                pass
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def _output(cmd, timeout, service, body):
    """Run cmd with body on its stdin to the end and return what it printed.

    It runs in a fresh empty directory rather than a project or the home
    directory. That keeps project instructions, repositories and ordinary
    personal files outside the cleanup CLI's working context; the directory is
    removed with anything the provider happened to create in it.
    """
    binary = cmd[0]
    found = shutil.which(binary)
    if not found:
        raise CleanupError(t(
            "{binary} not found. Install it, or have OpenRouter clean up "
            "instead, under Settings → API and models.", binary=binary,
        ))
    # The path rather than the name: npm installs these as .cmd shims, and
    # CreateProcess appends .exe and nothing else, so a name which() answered
    # for is still a file it refuses to start.
    cmd = [found, *cmd[1:]]
    try:
        with tempfile.TemporaryDirectory(prefix="dikte-cleanup-") as working:
            done = _run(cmd, cwd=working, input=body, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise CleanupError(t("{service} did not finish within {seconds} seconds.",
                             service=service, seconds=timeout)) from None
    except OSError as exc:
        raise CleanupError(t("Could not run {binary}: {error}",
                             binary=binary, error=exc)) from exc
    if done.returncode != 0:
        raise CleanupError(assistant.last_line(done.stderr) or t(
            "{service} exited with code {code}.",
            service=service, code=done.returncode))
    return (done.stdout or "").strip()


# --- the providers, one row each ---------------------------------------------
#
# What a provider is, in one place: what the settings window calls it, the
# setting that holds its key ("" for the ones that need none), the setting that
# holds its model and what stands in when that is left blank, the program it
# runs ("" for the ones that need none), and how it is run. Adding one is
# adding a row: the minutes' pre-flight check, the settings box and the
# history's model name all read the rows.
#
# In the order they answer in. A request to OpenRouter is over in a second, a
# model here takes a little longer and costs nothing, and the two CLIs the agent
# can run on open a whole session to do the smaller job.
Cleaner = collections.namedtuple("Cleaner", "label key model fallback executable run")
CLEANERS = {
    "openrouter": Cleaner("OpenRouter", "openrouter_api_key", "cleanup_model",
                          "", "", _openrouter),
    "google": Cleaner("Google AI Studio", "google_api_key",
                      "cleanup_google_model", "", "", _google),
    "zai": Cleaner("Z.ai", "zai_api_key", "cleanup_zai_model", "", "", _zai),
    "local": Cleaner("This machine (llama.cpp)", "", "local_llm_model", "", "",
                     _local),
    "claude": Cleaner("Claude Code", "", "cleanup_claude_model", "haiku",
                      "claude", _claude),
    "codex": Cleaner("Codex", "", "cleanup_codex_model", "codex", "codex",
                     _codex),
    "agy": Cleaner("Antigravity", "", "cleanup_agy_model", "agy", "agy", _agy),
}
PROVIDERS = tuple(CLEANERS)
