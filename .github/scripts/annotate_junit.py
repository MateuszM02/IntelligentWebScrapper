"""Turn pytest output into GitHub annotations (readable without downloading logs).

usage: annotate_junit.py report.xml [pytest.log]
Falls back to the tail of the raw log when pytest died before writing the report.
"""
import os
import sys
import xml.etree.ElementTree as ET

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")   # Windows consoles default to cp1252
    except Exception:  # noqa: BLE001
        pass


def esc(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def tail_of_log() -> None:
    if len(sys.argv) > 2 and os.path.exists(sys.argv[2]):
        with open(sys.argv[2], "rb") as fh:
            raw = fh.read()
        encoding = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8"   # PowerShell 5 writes UTF-16
        lines = raw.decode(encoding, errors="replace").splitlines()
        print(f"::error title=pytest output (last lines)::{esc(chr(10).join(lines[-45:])[-3500:])}")
    else:
        print("::error title=pytest::no report and no log were produced")


if not os.path.exists(sys.argv[1]):
    tail_of_log()
    sys.exit(0)

found = False
tree = ET.parse(sys.argv[1])
for case in tree.iter("testcase"):
    for kind in ("failure", "error"):
        node = case.find(kind)
        if node is not None:
            found = True
            body = (node.get("message", "") + "\n" + (node.text or "")).strip()
            print(f"::error title={esc(case.get('classname', '') + '::' + case.get('name', ''))}::{esc(body[-1800:])}")
if not found:
    tail_of_log()
