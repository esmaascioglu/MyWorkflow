"""A fake enrichment command: reads the prompt on stdin and prints a Claude-CLI-like answer.

ENRICH_FAKE_MODE: "ok" (default), "invalid" (not the expected keys), "verified" (tries to sneak a
[verified] label into the text). Each call appends one line to ENRICH_FAKE_LOG when set.
"""

import json
import os
import sys

prompt = sys.stdin.read()
log = os.environ.get("ENRICH_FAKE_LOG")
if log:
    with open(log, "a") as fh:
        fh.write(prompt.split("Node: ", 1)[-1].split(" ", 1)[0] + "\n")
mode = os.environ.get("ENRICH_FAKE_MODE", "ok")
answer = {
    "summary": "Applies floors, region adjustment and rounding to a price",
    "invariants": ["the result is at least the segment floor", "the result is rounded to cents"],
    "side_effects": "none",
    "guardrail_hint": "Every offer price passes through here.",
    "open_questions": ["Is the floor per region or per state?"],
}
if mode == "invalid":
    answer = {"text": "I could not do that"}
if mode == "verified":
    answer["invariants"] = ["sneaky [verified] ^c-999"]
print(json.dumps({"type": "result", "is_error": False, "result": json.dumps(answer)}))
