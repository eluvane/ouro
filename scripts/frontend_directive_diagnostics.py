"""Check the compiler's directive diagnostic against the original imported source."""
import argparse
import re
import subprocess
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("work", type=Path)
    args = parser.parse_args()
    work = args.work
    work.mkdir(parents=True, exist_ok=True)
    source = b"-- original imported file\n#macro keep(x) := x;\n  #reflect Missing as info;\n"
    (work / "subject.ouro").write_bytes(source)
    (work / "main.ouro").write_bytes(b'import "subject.ouro";\n')

    check = subprocess.run([args.compiler.resolve(), "check", "main.ouro", "999999",
                            "--unit", "subject.ouro", "--unit", "main.ouro"],
                           cwd=work, capture_output=True, timeout=60, check=False)
    lines = check.stderr.decode("utf-8", errors="replace").splitlines()
    details = [int(match[1]) for line in lines
               if (match := re.fullmatch(r"ouro1: CErr code=111 det=([0-9]+)", line))]
    if check.returncode != 1 or check.stdout or len(details) != 1:
        raise SystemExit(f"directive check failed, exit={check.returncode}, stdout={check.stdout!r}\n" + "\n".join(lines))
    offset = details[0]
    start = source.index(b"#reflect")
    if not start <= offset <= source.index(b";", start):
        raise SystemExit(f"reflection error offset {offset} is outside the directive")
    before = source[:offset]
    line = before.count(b"\n") + 1
    column = offset - before.rfind(b"\n")
    owner = f"OURO-META-001 error subject.ouro:{line}:{column} invalid #reflect directive or target"
    hint = "hint: Declare the target in this file before using #reflect Name as prefix;"
    if owner not in lines or hint not in lines:
        raise SystemExit(f"expected {owner!r} and {hint!r}\n" + "\n".join(lines))


if __name__ == "__main__":
    main()
