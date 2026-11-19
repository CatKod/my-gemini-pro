"""Launch one `agy` research run with the prompt passed as a single argv element.

PowerShell 5.1 splits a multi-line prompt into many argv entries, so agy rejects it.
Python's subprocess.list2cmdline quotes it correctly.
"""
import subprocess
import sys
from pathlib import Path

# The research folder this launcher belongs to.
RESEARCH = Path(__file__).resolve().parent

AGY = r"C:\Users\kimvi\AppData\Local\agy\bin\agy.exe"


def main():
    name = sys.argv[1]
    model = sys.argv[2] if len(sys.argv) > 2 else "gemini-3.8-flash-high"
    effort = sys.argv[3] if len(sys.argv) > 3 else "high"

    prompt = (RESEARCH / "raw" / "prompts" / f"{name}.txt").read_text(encoding="utf-8").strip()

    cmd = [
        AGY,
        "--dangerously-skip-permissions",
        "--model", model,
        "--effort", effort,
        "--print-timeout", "1800s",
        "--print", prompt,
    ]
    out = (RESEARCH / "raw" / "outputs" / f"{name}.out.txt").open("w", encoding="utf-8")
    err = (RESEARCH / "raw" / "outputs" / f"{name}.err.txt").open("w", encoding="utf-8")
    proc = subprocess.Popen(cmd, cwd=str(RESEARCH), stdout=out, stderr=err,
                            stdin=subprocess.DEVNULL)
    print(f"{name}: pid={proc.pid} model={model} effort={effort}")


if __name__ == "__main__":
    main()
