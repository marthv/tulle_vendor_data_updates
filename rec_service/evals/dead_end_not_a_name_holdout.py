"""Hold-out check for dead_ends.not_a_name (REC_DEAD_END_FIXES): runs the rule over every real "We don't have X in Tulle yet"
answer in the usage study and prints which messages would now go to the model. Not tuned on: read the list and judge it.
usage: python evals/dead_end_not_a_name_holdout.py path/to/pairs.json"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import dead_ends  # noqa: E402
import lookup  # noqa: E402

pairs = json.load(open(sys.argv[1], encoding="utf8"))
missed = [x for x in pairs if str(x.get("a", "")).startswith("We don't have ") and " in Tulle yet" in x["a"]]
model, kept = [], []
for x in missed:
    t = x["q"]
    q = lookup.detect(t)      # None: today's lookup already hands it to the model
    (model if q is None or dead_ends.not_a_name(t, q) else kept).append(t)
print("missed names: %d | to the model: %d | kept: %d" % (len(missed), len(model), len(kept)))
print("TO THE MODEL:\n  " + "\n  ".join(map(repr, model)))
print("KEPT:\n  " + "\n  ".join(map(repr, kept)))
