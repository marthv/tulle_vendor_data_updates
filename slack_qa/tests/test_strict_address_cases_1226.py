"""Regression cases for dedupe.street_conflict, from the two independent checks of 2026-12-26 (the checker's own adversarial
pairs). Written by the builder after the checks, so it is a guard against these coming back, not proof of the rule."""
import pytest

import dedupe

DIFFERENT = [
    ("120 Main St, Austin, TX 78701", "120 Oak Ave, Austin, TX 78701"), ("120 Main St, Austin, TX", "Oak Avenue, Austin, TX"),
    ("12A Main St, Austin, TX", "40B Main St, Austin, TX"), ("The Grand Hall, 120 Main St, Austin, TX", "300 Oak Ave, Austin, TX"),
    ("120 Main St, Austin, TX", "120 Main St, Dallas, TX"), ("120 Main St Suite 200, Austin, TX", "120 Main St Suite 300, Austin, TX"),
    ("120 Main St, 200", "120 Main St, 300"), ("Oak Avenue, Austin, TX 78701", "Pine Road, Austin, TX 78701"),
    ("5th Avenue, New York, NY", "6th Avenue, New York, NY"), ("One Main Street, Boston, MA", "Two Main Street, Boston, MA"),
    ("Pier 60, New York, NY", "Pier 94, New York, NY"), ("County Road 12, Bertram, TX", "County Road 88, Bertram, TX"),
    ("39-20 Broadway, Queens, NY", "41-15 Broadway, Queens, NY"), ("120-B Main St, Austin, TX", "120-D Main St, Austin, TX"),
    ("Via Roma 12, Firenze", "Via Roma 40, Firenze"), ("Km 12, Carretera Federal", "Km 20, Carretera Federal"),
    ("120, Main Street, Austin, TX", "450, Main Street, Austin, TX"), ("120 Park Ave, New York, NY", "120 Park Ave S, New York, NY"),
    ("120 Main St, Miami, FL", "120 Main St, Miami Beach, FL"), ("1 Ocean Dr, Newport, RI", "1 Ocean Dr, Newport Beach, CA"),
    ("PO Box 12, Tyler, TX", "PO Box 99, Tyler, TX"), ("120 Main St, 2nd Floor, Austin, TX", "120 Main St, 9th Floor, Austin, TX"),
    ("120 Main St, Level 2, Austin", "120 Main St, Level 9, Austin"), ("120 Main St, Rooftop, Austin", "120 Main St, Lower Level, Austin"),
    ("120 Main St, Portland", "120 Main St, South Portland"), ("120 Main St, Cedar Park TX", "120 Main St, Cedar Hill TX"),
    ("120 Main St, Austin", "120 Main St, Dallas TX"),
    # the third check's passes (QA_RECHECK_2026-12-26) and the outside check's two (CHECKER.md 2.1, 2.2)
    ("Dallas, TX", "120 Main St, Austin, TX"), ("PO Box 9, Dallas, TX", "120 Main St, Austin, TX"), ("Austin, TX 78701", "120 Main St, Dallas, TX"),
    ("Broadway, New York, NY", "120 Main St, New York, NY"), ("The Plaza, New York, NY", "45 Rockefeller Plaza, New York, NY"),
    ("120 Oak, Austin, TX 78701", "120 Oak Ridge Rd, Austin, TX 78701"), ("120 County Rd, Bertram, TX 78605", "120 County Rd 12, Bertram, TX 78605"),
    ("120 Highway 9, Tyler, TX 75701", "120 Highway 9 Bypass, Tyler, TX 75701"), ("120 Main St, Second Floor, Austin, TX", "120 Main St, Ninth Floor, Austin, TX"),
    ("120 Main St, Hall A, Austin, TX", "120 Main St, Hall B, Austin, TX"), ("120 Main St, East Wing, Austin, TX", "120 Main St, West Wing, Austin, TX"),
    ("120 Main St Miami, FL", "120 Main St Miami Beach, FL"), ("10 High Street, London SE1 9GF", "10 High Street, London NW3 1QG"),
    ("120 Main St, Alpha, TX 12345", "120 Main St, Beta, TX 12345"), ("120 Park Ave, New York, NY 10017", "120 Park Ave Extension, New York, NY 10017"),
    # an address that opens with a venue's name cannot be read as the same place: a card (was listed as "same" before the rebuild)
    ("The Grand Hall, 120 Main St, Austin, TX", "120 Main St, Austin, TX"),
]
SAME = [
    ("140 9th Ave N, Maplewood, TN 37001", "140 9th Ave N\tMaplewood"), ("2 B Ln, Tyler, TX 75701", "PO Box 9, Tyler, TX 75701"),
    ("Cedar Hollow IL", "4410 Fenn Rd, Cedar Hollow, IL, 60001"), ("", "120 Main St, Austin"),
    ("2002 Lemon Ave, Marsh-On-The-Lake, FL 34001", "2002 Lemon Avenue, Marsh-on-the-Lake, FL, 34001"),
    ("120 Main St, Ft. Worth, TX", "120 Main St, Fort Worth, TX"),
    ("314 Harbor Ave Elmford NC 27001", "314 Harbor Avenue, Elmford, NC 27001"), ("120 Main St, Austin TX", "120 Main St, Austin, TX, USA"),
    ("52 Willow Springs Rd #2325, Dunmore, GA 30001", "52 Willow Springs Rd, Dunmore, GA 30001"), ("Oak Avenue, Austin, TX", "Oak Ave, Austin, TX"),
    ("12 Elm St, Charleston, South Carolina", "12 Elm St, Charleston, SC"),
]


def row(addr):
    return {"Name": "Oak Barn", "Address": addr, "Place_ID": "ChIJsame", "Website": ""}


@pytest.mark.parametrize("a,b", DIFFERENT)
def test_two_different_places_never_pass_the_strict_rule_even_with_one_place_id(a, b):
    assert dedupe.street_conflict(row(a), row(b)) and dedupe.street_conflict(row(b), row(a))
    assert dedupe.strict_identity([row(a), row(b)])


@pytest.mark.parametrize("a,b", SAME)
def test_one_place_written_two_ways_is_not_a_conflict(a, b):
    assert not dedupe.street_conflict(row(a), row(b)) and not dedupe.street_conflict(row(b), row(a))
