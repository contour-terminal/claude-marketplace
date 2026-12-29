#!/usr/bin/env python3
"""Self-test for count.sh, against small trees in a temporary directory."""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "count.sh"
failures: list[str] = []


def check(name: str, actual: object, expected: object) -> None:
    good = actual == expected
    print(("ok   " if good else "FAIL ") + name + ("" if good else f" — expected {expected}, got {actual}"))
    if not good:
        failures.append(name)


def count(files: dict[str, int], *scopes: str, git: bool = True) -> tuple[dict[str, tuple[int, int, int]], str]:
    """Counts a tree of files with so many lines; gives (code, test, files) by module, and the whole output."""
    with tempfile.TemporaryDirectory() as folder:
        for name, lines in files.items():
            path = Path(folder, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x\n" * lines)
        if git:
            subprocess.run(["git", "init", "-q"], cwd=folder, check=True)
            subprocess.run(["git", "add", "-A"], cwd=folder, check=True)
        out = subprocess.run(["bash", str(SCRIPT), *scopes], cwd=folder, check=True, capture_output=True, text=True).stdout
    rows = re.findall(r"^(\S+) +(\d+) +(\d+) +\d+ +(\d+) +[\d.,]+%$", out, re.MULTILINE)
    return {name: (int(code), int(test), int(number)) for name, code, test, number in rows}, out


# The layout of an Unreal project: capitals, and tests beside the sources.
UNREAL = {
    "Source/Core/a.cpp": 10,
    "Source/View/b.cpp": 20,
    "Source/ThirdParty/lib/c.cpp": 1000,
    "Tests/Core/a_check.cpp": 5,
    "Tests/Program/d.cpp": 3,
    "Tests/main.cpp": 1,
    "Tools/e.py": 7,
}
rows, out = count(UNREAL)
check("capital Source/ and Tests/", rows, {
    "Core": (10, 5, 2), "View": (20, 0, 1), "Tests": (0, 4, 2), "Tools": (7, 0, 1), "TOTAL": (37, 9, 6)})
check("vendored code is reported apart", "Vendored, not counted: 1000 lines in 1 files" in out, True)
rows, out = count(UNREAL, git=False)
check("the same without git", rows.get("TOTAL"), (37, 9, 6))
check("vendored code is reported without git", "Vendored, not counted: 1000 lines" in out, True)

rows, out = count(UNREAL, "Source/ThirdParty")
check("a scope of vendored code counts it", rows.get("TOTAL"), (1000, 0, 1))
rows, out = count(UNREAL, "Tests/Core")
check("a scope of tests finds their module", rows, {"Core": (0, 5, 1), "TOTAL": (0, 5, 1)})

rows, out = count({"src/core/a.cpp": 10, "src/core/a_test.cpp": 4, "src/core/tests/b.cpp": 2, "main.c": 1})
check("small src/ as ever", rows, {"core": (10, 6, 3), "(root)": (1, 0, 1), "TOTAL": (11, 6, 4)})
check("nothing vendored, nothing said", "Vendored" in out, False)

for folder in ("vendor", "third_party", "third-party", "3rdparty", "ThirdParty"):
    rows, out = count({"src/core/a.cpp": 10, f"{folder}/b.c": 50})
    check(f"{folder}/ is vendored", rows.get("TOTAL"), (10, 0, 1))
rows, out = count({"src/vendoring/a.cpp": 10, "src/core/vendor.cpp": 5})
check("only whole directory names are vendored", rows.get("TOTAL"), (15, 0, 2))

print(f"\n{len(failures)} failed" if failures else "\nall passed")
sys.exit(1 if failures else 0)
