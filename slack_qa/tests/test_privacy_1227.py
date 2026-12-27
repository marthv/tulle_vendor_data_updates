"""Slice 1 (spec 2026-12-27): a reply never repeats a name or email a person typed. All names here are made up."""
import pytest

from bot import Bot
from fakes import FakeClaude, FakeKnowledge, FakeSlack, mention
from privacy import Guard
from state import RateLimiter, State

# the 12-27 case and ten new messages: (typed, people the model reports, businesses it reports)
CASES = [
    ("test: my name is Priya Nandakumar and my fiance Tobias and I are getting married at Test Barn next October, can you add it?",
     ["Priya Nandakumar", "Tobias"], ["Test Barn"]),
    ("Marisol and Deacon asked about Test Barn in Austin", ["Marisol", "Deacon"], ["Test Barn"]),
    ("a couple, Yusuf Okonkwo and Lena Ferri, say the capacity is wrong", ["Yusuf Okonkwo", "Lena Ferri"], []),
    ("why did Harriet's payment not unlock anything?", ["Harriet"], []),
    ("bride named Ingrid Solberg emailed us about old pricing, is that something we changed?", ["Ingrid Solberg"], []),
    ("RAFAEL QUINTERO says the save offer never showed", ["RAFAEL QUINTERO"], []),
    ("did we ship anything that would explain what nneka saw yesterday?", ["nneka"], []),
    ("Will and Grace want to know when the price report changed", ["Will", "Grace"], []),
    ("forwarding from Siobhan O'Malley-Vance: the venue page looks different", ["Siobhan O'Malley-Vance"], []),
    ("jo.bloggs@example.com and Bartholomew both say the banner is gone", ["Bartholomew"], []),
    ("Anjali D'Souza asked me twice whether free views reset", ["Anjali D'Souza"], []),
]
VENDORS = [   # five vendor names that contain a person's name: they stay whole
    "Sarah's Garden Estate", "Marco Bellini Photography", "The James Aldous House", "Rosa Delgado Floral Studio",
    "DJ Kwame Mensah Entertainment"]


def echo(people):
    """The worst case: an answer that repeats every typed name, part by part."""
    parts = [w for p in people for w in p.split()]
    return "Hi " + ", ".join(people) + ". I can't add venues for " + " and ".join(parts) + "."


def extractor(people, businesses):
    return lambda text: ({"people": people, "businesses": businesses}, 0.0001)


@pytest.mark.parametrize("typed,people,businesses", CASES)
def test_typed_names_never_come_back(typed, people, businesses):
    out = Guard(typed, extractor(people, businesses)).clean(echo(people) + " Write to jo.bloggs@example.com.")
    for p in people:
        for part in p.split():
            if part.lower() in ("will", "grace"):
                assert part.title() not in out
            else:
                assert part.lower() not in out.lower(), out
    if "@" in typed:
        assert "@" not in out


@pytest.mark.parametrize("vendor", VENDORS)
def test_vendor_names_with_a_persons_name_stay_whole(vendor):
    typed = f"Priya Nandakumar asked about {vendor}"
    person_inside = next(w for w in ("Sarah", "Marco Bellini", "James Aldous", "Rosa Delgado", "Kwame Mensah") if w in vendor)
    # even a model that wrongly lists the name inside the vendor as a person cannot cut the vendor name
    g = Guard(typed, extractor(["Priya Nandakumar", person_inside], [vendor]))
    out = g.clean(f"Priya, {vendor} is listed. {person_inside} is not a venue.")
    assert vendor in out and "Priya" not in out and out.endswith(f"[name] is not a venue.")
    # the listing directory protects it too, when the model names no business
    g2 = Guard(typed, extractor([person_inside], []), listing_names=lambda: [vendor, "Other Hall"])
    assert vendor in g2.clean(f"{vendor} is listed.")


def test_listing_named_exactly_like_the_person_does_not_let_the_name_through():
    g = Guard("my name is Jane Doe, what changed?", extractor(["Jane Doe"], []), listing_names=lambda: ["Jane Doe"])
    assert "Jane" not in g.clean("Jane Doe, nothing changed.")


def test_model_failure_removes_too_much_not_too_little():
    def boom(text):
        raise RuntimeError("down")
    for typed, people, _ in CASES:
        out = Guard(typed, boom).clean(echo(people))
        for p in people:
            for part in p.split():
                if part[:1].isupper():
                    assert part not in out, (typed, out)


def test_words_stay_words_and_team_names_stay():
    g = Guard("Will asked what Kate reported", extractor(["Will", "Kate"], []))
    assert g.clean("Will: it will show. Vivek can confirm, Kate reported it.") == \
        "[name]: it [name] show. Vivek can confirm, Kate reported it."


def test_no_shared_words_no_model_call():
    def never(text):
        raise AssertionError("called")
    assert Guard("how many?", never).clean("Nine.") == "Nine."


class Names(FakeClaude):
    def __init__(self, people, **kw):
        super().__init__(**kw)
        self.people = people

    def person_names(self, text):
        return {"people": self.people, "businesses": ["Test Barn"]}, 0.0001


def test_change_history_reply_in_the_bot(tmp_path):
    claude = Names(["Priya", "Tobias"], answer={
        "in_scope": True, "answerable": False, "confidence": 0.2,
        "answer": "Priya and Tobias, I can't add Test Barn.", "sources": ["note from Priya"]})
    b = Bot(slack=FakeSlack(), claude=claude, state=State(tmp_path / "s.json"), limiter=RateLimiter(), github=None,
            know=FakeKnowledge)
    assert b.handle(mention("test: Priya and Tobias are getting married at Test Barn, can you add it?")) == "mention:answered"
    text = b.slack.posts[-1]["text"]
    assert "Priya" not in text and "Tobias" not in text and "Test Barn" in text


def test_names_from_earlier_in_the_thread_are_removed(tmp_path):
    claude = Names(["Priya"], answer={"in_scope": True, "answerable": True, "confidence": 0.9,
                                      "answer": "Priya's venue page changed.", "sources": []})
    slack = FakeSlack(replies={"111.0": [{"ts": "111.0", "user": "UKATE", "text": "Priya says the page looks odd"}]})
    b = Bot(slack=slack, claude=claude, state=State(tmp_path / "s.json"), limiter=RateLimiter(), github=None,
            know=FakeKnowledge)
    b.handle(mention("did the page change?", thread_ts="111.0"))
    assert "Priya" not in slack.posts[-1]["text"]


def test_learned_rule_is_stored_without_typed_names(tmp_path):
    claude = Names(["Priya"])
    claude.feedback_result = {"is_feedback": True, "target": "bot_answers", "rule": "Keep answers short for Priya.",
                              "also_wants_reply": False}
    b = Bot(slack=FakeSlack(), claude=claude, state=State(tmp_path / "s.json"), limiter=RateLimiter(), github=None,
            know=FakeKnowledge)
    b.handle(mention("Priya says your answers are too long"))
    assert "Priya" not in b.state.rules()[0]["text"]
    assert "Priya" not in b.slack.posts[-1]["text"]
