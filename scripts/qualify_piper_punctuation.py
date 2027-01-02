"""P30 synthetic-only dictionary identity and symbol transformation policy.

Require the reviewed English and implicit base dictionaries from 0.12.1.
Use packaged symbols.dic rules only; no user dictionaries or emoji expansion.
Never synthesize or change punctuation here.
"""
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess

PACKAGE = "speech-dispatcher-0.12.1-9.fc45.x86_64"
RPM = Path("/usr/bin/rpm")
DICTIONARY = Path("/usr/share/speech-dispatcher/locale/en/symbols.dic")
SHA256 = "b04b2fc991e23c547665e25df35d9062e74273dbae9a22e437ba41afe154aa32"
BASE_DICTIONARY = Path("/usr/share/speech-dispatcher/locale/base/symbols.dic")
BASE_SHA256 = "34dc6ef50bfe55c750726146bea1fd947b7ad279c70ea75dd810a22bd24bb5ce"
MAX_DICTIONARY_BYTES = 128 * 1024
CONFIG = 'SymbolsPreproc "char"\nSymbolsPreprocFile "symbols.dic"\n'
LEVELS = ("none", "some", "most", "all")
TEXT = "Ready.\n.\nRead * (tag), please."
# These are source-derived semantic expectations, not a replacement algorithm.
# Whitespace introduced by symbol substitution is not a pronunciation decision.
EXPECTED = (
    "Ready. Read (tag), please.",
    "Ready. dot Read star (tag), please.",
    "Ready. dot Read star left paren(tag right paren), please.",
    "Ready dot. dot Read star left paren(tag right paren) comma, please dot.",
)
CASES = tuple(case for level, expected in zip(LEVELS, EXPECTED)
              for case in ((level, "SPEAK", TEXT, expected), (level, "CHAR", ".", "dot"))) + (
                  ("none", "SPEAK", TEXT, EXPECTED[0]),)


def cases(manual=None):
    """Select only fixed qualification scenarios; no caller-provided text."""
    if manual is None:
        return CASES
    if manual == "text":
        return tuple(case for case in CASES if case[1] == "SPEAK")
    if manual == "character":
        return tuple(case for case in CASES if case[1] == "CHAR")
    raise ValueError("P30 unknown manual scenario")


def manual_instruction(manual, number):
    selected = cases(manual)
    if manual is None or not 1 <= number <= len(selected):
        raise ValueError("P30 invalid manual sample")
    level = selected[number - 1][0]
    reset = " Reset to None." if manual == "text" and number == len(selected) else ""
    subject = "Punctuation text" if manual == "text" else "Explicit character"
    return f"{subject} {number} of {len(selected)}. Level {level.capitalize()}.{reset}"


def reviewed_sources():
    # speech_symbols_processor_new always supplements the locale source
    # with base. Preserve that order and verify both exact installed files.
    return (("en", DICTIONARY, SHA256), ("base", BASE_DICTIONARY, BASE_SHA256))


def verify_dictionary_bytes(path, expected):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_DICTIONARY_BYTES:
            raise ValueError(f"P30 invalid dictionary file: {path}")
        data = stream.read(MAX_DICTIONARY_BYTES + 1)
    observed = hashlib.sha256(data).hexdigest()
    if len(data) != info.st_size or observed != expected:
        raise ValueError(f"P30 dictionary bytes differ from reviewed baseline: {path}; "
                         f"expected SHA256 {expected}; observed {observed}")


def dictionary_identity(dispatcher):
    """Read-only exact package/bytes check, before and after the private run."""
    localized = DICTIONARY.parent.parent / "en_GB" / DICTIONARY.name
    if localized.exists() or localized.is_symlink():
        raise ValueError("P30 unexpected en_GB symbols dictionary; review precedence")
    sources = reviewed_sources()
    for path in (dispatcher, *(source[1] for source in sources)):
        result = subprocess.run([str(RPM), "-qf", str(path)], capture_output=True,
                                stdin=subprocess.DEVNULL, timeout=5,
                                env={"PATH": "/usr/bin:/usr/sbin", "LANG": "C.UTF-8"})
        if result.returncode or result.stdout.strip() != PACKAGE.encode("ascii"):
            raise ValueError(f"P30 unreviewed Speech Dispatcher RPM ownership: {path}")
    for _, path, digest in sources:
        verify_dictionary_bytes(path, digest)
    return {"package": PACKAGE, "path": str(DICTIONARY), "sha256": SHA256,
            "language": "en-gb", "dictionary_locale": "en",
            "symbols_preproc": "char", "files": ["symbols.dic"],
            "sources": [{"locale": locale, "path": str(path), "sha256": digest}
                        for locale, path, digest in sources]}


# 0.12.1 logs the second, non-localized user-config lookup without
# the "for 'locale'" clause. Separate it from both localized attempts.
LOAD_ATTEMPT = re.compile(r"Trying to load symbols\.dic(?: for '([^']+)')? from '([^']+)'")
TRANSFORM = re.compile(r"(?m)^.*?\b(before|after): \|([^|]*)\|")
MAX_DIAGNOSTIC_RECORDS = 32
MAX_DIAGNOSTIC_CHARS = 384


def dictionary_load_attempts(log):
    """Report each lookup and the first observed terminal before the next."""
    attempts = list(LOAD_ATTEMPT.finditer(log))
    result = []
    for i, attempt in enumerate(attempts):
        end = attempts[i + 1].start() if i + 1 < len(attempts) else len(log)
        terminal = re.search(r"(?m)^.*?(Failed to open file[^\r\n]*|Successful)\r?$",
                             log[attempt.end():end])
        result.append({"locale": attempt[1], "source": attempt[2],
                       "terminal": ("successful" if terminal[1] == "Successful" else "failed")
                       if terminal else "missing"})
    return result


def verify_dictionary_load(log):
    """Observe exactly the reviewed English source followed by native base."""
    attempts = dictionary_load_attempts(log)
    successful = [(a["locale"], a["source"]) for a in attempts if a["terminal"] == "successful"]
    expected = [(locale, str(path)) for locale, path, _ in reviewed_sources()]
    if (any(a["terminal"] == "missing" for a in attempts) or successful != expected):
        raise ValueError("P30 effective dictionary loads were not the reviewed English and base files")


def failure_evidence(log):
    """Bounded initial loader/transform evidence from the private synthetic log.

    Preserve even unrecognized load-line formats for diagnosis; do not relax
    the selection predicate or save the potentially large audio debug log.
    """
    loader = []
    for line in log.splitlines():
        match = re.search(r"Trying to load [^\r\n]*|Failed to open file[^\r\n]*|\bSuccessful\s*$", line)
        if match:
            loader.append(match[0][:MAX_DIAGNOSTIC_CHARS])
    transforms = [{"stage": m[1], "text": m[2][:MAX_DIAGNOSTIC_CHARS]}
                  for m in TRANSFORM.finditer(log)]
    attempts = dictionary_load_attempts(log)
    return {"loader_records": loader[:MAX_DIAGNOSTIC_RECORDS],
            "loader_record_count": len(loader),
            "parsed_attempts": [{**a, "source": a["source"][:MAX_DIAGNOSTIC_CHARS]}
                                for a in attempts[:MAX_DIAGNOSTIC_RECORDS]],
            "parsed_attempt_count": len(attempts),
            "symbol_transforms": transforms[:MAX_DIAGNOSTIC_RECORDS],
            "symbol_transform_count": len(transforms)}


def forwarded_cases(log, manual=None):
    """Match independent server before/after records to the fixed expectations.

    Preserve exact forwarded text for the module digest/length check. Normalize
    only whitespace for comparison with the source-derived semantic fixture;
    punctuation, token spelling, order and duplicate expansions remain exact.
    """
    selected = cases(manual)
    verify_dictionary_load(log)
    matches = list(TRANSFORM.finditer(log))
    commands = list(re.finditer(r"Command sent to output module: \|(SPEAK|CHAR|KEY|SOUND_ICON)\n\|", log))
    if len(matches) != 2 * len(selected) or len(commands) != len(selected):
        raise ValueError("P30 missing or extra symbol transformation or command records")
    result = []
    previous = -1
    for number, (level, command, source, expected) in enumerate(selected, 1):
        before, after = matches[(number - 1) * 2:number * 2]
        literal = after[2].replace("\r\n", "\n")
        outbound = commands[number - 1]
        if (not previous < before.start() < after.start() < outbound.start()
                or outbound[1] != "SPEAK"
                or (before[1], after[1]) != ("before", "after")
                or before[2].replace("\r\n", "\n") != source
                or not literal.isascii()
                or " ".join(literal.split()) != expected):
            raise ValueError(f"P30 request {number} {command} {level} symbol transformation mismatch")
        previous = outbound.start()
        result.append((literal, 0, 100, False))
    return tuple(result)
