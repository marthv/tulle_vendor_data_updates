"""Submission rows shaped like the real ones read first-hand on 2026-12-01 (vendor_submission 55/56, QA account 26)."""
import copy

SECRET = "TEST-SECRET-VALUE-9f3c"          # a fake; tests assert this string never appears anywhere visible

BIZ = {
    "id": 55, "vendor_account_id": 26, "vendor_id": "", "kind": "business_profile", "status": "pending",
    "review_note": "", "reviewed_by": "", "reviewed_at": 0, "withdrawn_at": 0, "created_at": 1796133092855,
    "payload": {"schema": 1, "name": "ZZ QA Test Florals", "category": "Florist", "city": "Brooklyn", "state": "NY",
                "bio": "QA profile.", "website": "https://tulle-qa.example", "instagram": "@tulletogether", "matched": None,
                "specialties": ["lgbtq"], "years_in_business": "2_5",
                "pricing": {"year": 2027, "basis": "minimum_spend", "starting_price": 4500,
                            "guide_link": "https://tulletogether.app/qa-guide",
                            "guide_file": {"name": "pricing_guide.pdf", "path": "/vault/abc/pricing_guide.pdf", "type": "pdf"}}},
}
INTEL = {
    "id": 56, "vendor_account_id": 26, "vendor_id": "V2919", "kind": "venue_intel", "status": "pending",
    "review_note": "", "reviewed_by": "", "reviewed_at": 0, "withdrawn_at": 0, "created_at": 1796133102733,
    "payload": {"schema": 1, "knowledge": "toured", "renew_by": "2027-12-01", "gate": {"answers": 5, "categories": 3},
                "venue": {"name": "Testa's Banquet Facility", "state": "Connecticut", "vendor_id": "V2919"},
                "proof": {"date": "2026-01", "link": "", "file": {"name": "qa_proof.png", "path": "/vault/xyz/qa_proof.png", "type": "image"}},
                "answers": {"decor": {"candles": "open_flame_ok"},
                            "timing": {"music_end": "10pm", "end_strictness": "very_strict"},
                            "load_in": {"vendor_entry": ["street_level"], "load_in_window": "under_2_hrs"}},
                "tips": [{"category": "timing", "text": "Strict on the curfew.", "credit": True}], "tags": []},
}
ACCOUNT = {"id": 26, "contact_name": "QA Tester", "company": "ZZ QA Test", "email": "qa@example.invalid", "status": "approved"}


def raw_queue(*rows):
    return {"accounts": [copy.deepcopy(ACCOUNT)], "claims": [], "messages": [], "submissions": [copy.deepcopy(r) for r in rows]}


class FakeXano:
    """Mutable stand-in for ep249 (GET) and ep252 (POST): the post really changes the row, so double clicks are testable."""
    def __init__(self, *rows):
        self.rows = {r["id"]: copy.deepcopy(r) for r in rows}
        self.posts = []
        self.gets = 0
        self.fail = None                      # (http code, server message) -> every post is refused like ep252 would

    class _R:
        def __init__(self, data, code=200):
            self._d, self.status_code = data, code
        def json(self):
            return self._d

    def get(self, url, params=None, timeout=None):
        self.gets += 1
        subs = sorted(self.rows.values(), key=lambda r: -r["created_at"])
        if params and params.get("status"):
            subs = [r for r in subs if r["status"] == params["status"]]
        return self._R(raw_queue(*subs))

    def post(self, url, json=None, timeout=None):
        self.posts.append((url, dict(json)))
        if self.fail:
            return self._R({"code": "ERROR_CODE_INPUT_ERROR", "message": self.fail[1], "payload": ""}, self.fail[0])
        r = self.rows[json["submission_id"]]
        if "link_vendor_id" in json:
            r["vendor_id"] = "" if json["link_vendor_id"] == "none" else json["link_vendor_id"]
        r["status"], r["reviewed_by"], r["reviewed_at"] = json["status"], json.get("actor", ""), 1796200000000
        if "review_note" in json:
            r["review_note"] = json["review_note"]
        elif json["status"] in ("pending", "approved"):
            r["review_note"] = ""             # ep252: pending, and approved without a note, always clear review_note
        return self._R(r)
