"""Check the added lines of a pull request for names, and ask for docs with the code.

1. Neutral names: no added line (or new file name) holds a word from the list: people,
   agents and own machines. The list is in the environment variable ``NEUTRAL_NAMES``, one
   word per line, from a repository secret. It never stands in the repository, and the log
   names the file and the line, never the word.
2. Docs: a change to source files without a change to the documentation gets a warning,
   unless the pull request carries the label ``no-docs``.

Standard library only. Exit code 1 when a name was found, 2 when the check could not run.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import subprocess
import sys
from collections.abc import Iterator

#: Texts that must name an author, files copied from elsewhere, and the lock files.
SKIP = ("LICENSE", "NOTICE", "*/ds/*", "*/vendor/*", "uv.lock", "*/uv.lock")
ADVICE = (
    "This line names a person, an agent or an own machine (word hidden). Use a neutral name, "
    "such as person-a, agent-a or server-a."
)
DOCS = ("docs/*", "README*", "*/README*", "INSTALL*", "SECURITY.md", "AGENTS.md")


def git(*args: str) -> str:
    command = ["git", "--literal-pathspecs", "-c", "core.quotePath=false", *args]
    done = subprocess.run(command, capture_output=True, check=False)  # noqa: S603 - fixed program
    if done.returncode:
        print(f"::error::git {args[0]} failed; the check could not run.")
        sys.exit(2)
    return done.stdout.decode("utf-8", errors="surrogateescape")


def matches(path: str, patterns: tuple[str, ...] | list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def skipped(path: str, extra: list[str]) -> bool:
    return matches(path, SKIP) or matches(path, extra)


def for_log(path: str) -> str:
    """A path as GitHub's log commands take it, so a strange file name cannot write its own."""
    path = path.encode("utf-8", errors="replace").decode("utf-8")
    for char, code in (("%", "%25"), ("\r", "%0D"), ("\n", "%0A"), (":", "%3A"), (",", "%2C")):
        path = path.replace(char, code)
    return path


def added_lines(base: str, path: str) -> Iterator[tuple[int, str]]:
    """The lines this branch adds to ``path``, with their number in the new file."""
    number = 0
    in_hunk = False
    diff = git("diff", "-U0", "--text", "--no-color", "--no-ext-diff", f"{base}...HEAD", "--", path)
    for line in diff.split("\n"):
        hunk = re.match(r"@@ -\S+ \+(\d+)", line)
        if hunk:
            number, in_hunk = int(hunk.group(1)), True
        elif in_hunk and line.startswith("+"):
            # Without the zero bytes a UTF-16 text reads as plain letters.
            yield number, line[1:].replace("\0", "")
            number += 1


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--base", required=True, help="the commit the pull request starts from")
    parser.add_argument("--skip", action="append", default=[], help="a file (pattern) to leave out")
    parser.add_argument("--source", action="append", default=[], help="a folder with source files")
    parser.add_argument("--labels", default="", help="the labels of the pull request, by comma")
    args = parser.parse_args()

    status = git("diff", "--name-status", "--no-renames", "-z", f"{args.base}...HEAD")
    fields = status.split("\0")[:-1]
    changed = dict(zip(fields[1::2], fields[0::2], strict=True))

    code = [path for path in changed if path.startswith(tuple(args.source))] if args.source else []
    documented = any(matches(path, DOCS) for path in changed)
    if code and not documented and "no-docs" not in args.labels.split(","):
        print(
            "::warning::The source changed, but no documentation did. Update the docs that "
            "describe it, or add the label no-docs."
        )

    words = [word.strip() for word in os.environ.get("NEUTRAL_NAMES", "").splitlines()]
    words = [re.escape(word) for word in words if word]
    if not words:
        print(
            "::warning::Secret NEUTRAL_NAMES is not available (not set yet, or a pull request "
            "from a fork or Dependabot); names were not checked."
        )
        return 0
    # Whole words, where a digit or an underscore ends a word too: user_name, name2.
    letter = r"[^\W\d_]"
    name = re.compile(rf"(?<!{letter})(?:{'|'.join(words)})(?!{letter})")

    found = 0
    for path, kind in changed.items():
        if kind == "D" or skipped(path, args.skip):
            continue
        # A name in the path itself would show in the log.
        shown = name.sub("***", path)
        if kind == "A" and shown != path:
            print(f"::error::The name of the new file {for_log(shown)} holds a name (hidden).")
            found += 1
        for number, line in added_lines(args.base, path):
            if name.search(line):
                print(f"::error file={for_log(shown)},line={number}::{ADVICE}")
                found += 1
    if not found:
        print("The added lines hold no names from the list.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
