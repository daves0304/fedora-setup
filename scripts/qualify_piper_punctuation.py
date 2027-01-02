"""P30 synthetic-only dictionary identity and symbol transformation policy.

The reviewed Fedora file matches Speech Dispatcher 0.12.1 upstream exactly.
Use the packaged English rules only; no user dictionaries or emoji expansion.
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


def dictionary_identity(dispatcher):
    """Read-only exact package/bytes check, before and after the private run."""
    localized = DICTIONARY.parent.parent / "en_GB" / DICTIONARY.name
    if localized.exists() or localized.is_symlink():
        raise ValueError("P30 unexpected en_GB symbols dictionary; review precedence")
    for path in (dispatcher, DICTIONARY):
        result = subprocess.run([str(RPM), "-qf", str(path)], capture_output=True,
                                stdin=subprocess.DEVNULL, timeout=5,
                                env={"PATH": "/usr/bin:/usr/sbin", "LANG": "C.UTF-8"})
        if result.returncode or result.stdout.strip() != PACKAGE.encode("ascii"):
            raise ValueError("P30 unreviewed Speech Dispatcher RPM ownership")
    fd = os.open(DICTIONARY, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_DICTIONARY_BYTES:
            raise ValueError("P30 invalid dictionary file")
        data = stream.read(MAX_DICTIONARY_BYTES + 1)
    if len(data) != info.st_size or hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("P30 dictionary bytes differ from reviewed baseline")
    return {"package": PACKAGE, "path": str(DICTIONARY), "sha256": SHA256,
            "language": "en-gb", "dictionary_locale": "en",
            "symbols_preproc": "char", "files": ["symbols.dic"]}


def verify_dictionary_load(log):
    """Observe the actual native loader selecting the pinned English file."""
    attempts = list(re.finditer(r"Trying to load symbols\.dic for '([^']+)' from '([^']+)'", log))
    successful = []
    for i, attempt in enumerate(attempts):
        end = attempts[i + 1].start() if i + 1 < len(attempts) else len(log)
        terminal = re.search(r"Failed to open file|\bSuccessful\b", log[attempt.end():end])
        if terminal and terminal[0] == "Successful":
            successful.append(attempt.groups())
    if not successful or any(item != ("en", str(DICTIONARY)) for item in successful):
        raise ValueError("P30 effective dictionary load was not the reviewed English file")


def forwarded_cases(log):
    """Match independent server before/after records to the fixed expectations.

    Preserve exact forwarded text for the module digest/length check. Normalize
    only whitespace for comparison with the source-derived semantic fixture;
    punctuation, token spelling, order and duplicate expansions remain exact.
    """
    verify_dictionary_load(log)
    matches = list(re.finditer(r"(?m)^.*?\b(before|after): \|([^|]*)\|", log))
    commands = list(re.finditer(r"Command sent to output module: \|(SPEAK|CHAR|KEY|SOUND_ICON)\n\|", log))
    if len(matches) != 2 * len(CASES) or len(commands) != len(CASES):
        raise ValueError("P30 missing or extra symbol transformation or command records")
    result = []
    previous = -1
    for number, (level, command, source, expected) in enumerate(CASES, 1):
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
