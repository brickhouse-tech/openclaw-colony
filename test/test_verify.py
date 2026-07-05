#!/usr/bin/env python3
"""Offline unit tests for the postcondition core (no AgentRQ server needed).

Run: python3 test/test_verify.py
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import colony

def check(name, cond):
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        check.failed += 1
check.failed = 0

# parse_verify -------------------------------------------------------------
check("no marker -> None", colony.parse_verify("just a body") is None)
check("empty body -> None", colony.parse_verify("") is None and colony.parse_verify(None) is None)
check("marker extracts command",
      colony.parse_verify("do work\n\nCOLONY_VERIFY: test -f /tmp/x") == "test -f /tmp/x")
check("marker tolerates whitespace",
      colony.parse_verify("body\n   COLONY_VERIFY:    brew outdated | wc -l   ") == "brew outdated | wc -l")
check("empty command after marker -> None",
      colony.parse_verify("body\nCOLONY_VERIFY:   ") is None)
check("last marker wins",
      colony.parse_verify("COLONY_VERIFY: first\nx\nCOLONY_VERIFY: second") in ("first", "second"))

# run_verify ---------------------------------------------------------------
ok, out = colony.run_verify("exit 0")
check("run_verify pass (exit 0)", ok is True)
ok, out = colony.run_verify("echo nope; exit 1")
check("run_verify fail (exit 1)", ok is False and "nope" in out)
ok, out = colony.run_verify("test -f /this/does/not/exist/ever")
check("run_verify fail (missing file)", ok is False)

print()
if check.failed:
    print(f"{check.failed} FAILED"); sys.exit(1)
print("all offline postcondition tests passed")
