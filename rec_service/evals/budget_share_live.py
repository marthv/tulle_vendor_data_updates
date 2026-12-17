"""Play a file of conversations through the REAL agent with the budget share switched on. SPENDS MONEY (model calls) and reads
the live search data, so it needs the owner's approval first: it prints an estimated cost and stops unless you pass --yes.

    python evals/budget_share_live.py conversations.json                 # estimate only, runs nothing
    python evals/budget_share_live.py conversations.json --yes --out run1.json

conversations.json: [{"id": "c1", "profile": {...optional profile fields...}, "turns": ["our budget is $50k for 120 guests in
Hudson Valley", "what about Fridays?"]}, ...]. Each conversation is replayed turn by turn, the model's own answers fed back
the way app.py stores them, and the chat's carried filters (search_filters) passed to the next turn.

Per turn it records: the tool inputs the model chose for the budget (budget_amount, budget_covers, as search_venues received
them), the searches it ran (states, guests, caps), the budget_share block each search returned, the cards, and the reply text.
Nothing is judged here: it is the raw record for someone else to grade.

Sets REC_BUDGET_SHARE=1 and REC_STATED_GUESTS=1 for this process only (nothing on Railway). Reads the test token like the other
evals (run_evals); never prints it.
"""
import argparse
import json
import os
import pathlib
import sys

os.environ["REC_BUDGET_SHARE"] = "1"
os.environ["REC_STATED_GUESTS"] = "1"
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

# Rough, per turn, from evals/replay_conversation.py ("~$0.25 per run" of six turns -> about $0.04 a turn) and a margin for
# the searches a budget question triggers. An ESTIMATE with a range, not a measurement: the run prints the real total after.
COST_PER_TURN_LOW, COST_PER_TURN_HIGH = 0.04, 0.12


def estimate(convs):
    turns = sum(len(c.get("turns") or []) for c in convs)
    return turns, round(turns * COST_PER_TURN_LOW, 2), round(turns * COST_PER_TURN_HIGH, 2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("conversations")
    ap.add_argument("--out", default="")
    ap.add_argument("--yes", action="store_true", help="the owner approved this cost: run it")
    a = ap.parse_args()
    convs = json.loads(pathlib.Path(a.conversations).read_text(encoding="utf-8"))
    turns, lo, hi = estimate(convs)
    print("%d conversations, %d turns. Estimated model cost: $%.2f to $%.2f (about $%.2f-$%.2f a turn; an estimate)."
          % (len(convs), turns, lo, hi, COST_PER_TURN_LOW, COST_PER_TURN_HIGH))
    if not a.yes:
        print("Not run. Re-run with --yes once the owner has approved this cost.")
        return
    import run_evals  # noqa: F401  (loads the test token and secrets the same way the other evals do)
    import agent
    import budget_share
    import config
    import guards
    assert config.budget_share_on(), "REC_BUDGET_SHARE and REC_STATED_GUESTS must both be on"
    token = os.environ["REC_TEST_TOKEN"]
    log = []
    real_resolve, real_merge = budget_share.resolve, agent.merge_filters

    def resolve(amount, covers, carried_amount=0, carried_kind=""):
        out = real_resolve(amount, covers, carried_amount, carried_kind)
        log.append({"tool_budget_inputs": {"budget_amount": amount, "budget_covers": covers},
                    "carried_in": {"amount": carried_amount, "kind": carried_kind},
                    "applied": {k: out[k] for k in ("amount", "kind", "cap", "venue_fee_limit", "carried")}})
        return out

    def merge(call, active, relax=None):
        log.append({"search": {k: call.get(k) for k in ("states", "guests", "max_venue_fee", "max_food_per_person", "city")},
                    "relax": relax})
        return real_merge(call, active, relax)
    budget_share.resolve, agent.merge_filters = resolve, merge
    results, total = [], 0.0
    for c in convs:
        msgs, active, rec = [], None, []
        for ask in c.get("turns") or []:
            msgs.append({"role": "user", "content": ask})
            log.clear()
            res, usage = agent.run(token, {"id": 0}, True, list(msgs), profile_override=c.get("profile") or None,
                                   active_filters=active)
            cost = guards.cost_usd(usage["model"], usage)
            total += cost
            msgs.append({"role": "assistant", "content": res["text"]})
            active = res.get("search_filters") or active
            rec.append({"user": ask, "reply": res["text"], "cards": [{"vendor_id": x.get("vendor_id"), "name": x.get("name"),
                                                                       "estimate_total": x.get("estimate_total")}
                                                                      for x in res.get("cards") or []],
                        "model_inputs": list(log), "search_filters": res.get("search_filters"), "cost_usd": round(cost, 4)})
        results.append({"id": c.get("id"), "turns": rec})
    print("Done. Actual model cost: $%.2f" % total)
    if a.out:
        pathlib.Path(a.out).write_text(json.dumps(results, indent=1), encoding="utf-8")
        print("Wrote", a.out)


if __name__ == "__main__":
    main()
