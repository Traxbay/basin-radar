import pytest

from ingest.ndic import best_match, format_api, operator_key

# canonical first, as the loader sees them (most frequent spelling first)
SPELLINGS = {
    "Prairie Ridge Energy LLC": ["PRAIRIE RIDGE ENERGY LLC", "Prairie Ridge Energy, L.L.C."],
    "Northern Plains Petroleum Inc": ["NORTHERN PLAINS PETROLEUM, INC.", "N. Plains Petroleum"],
    "Little Missouri Resources LP": ["LITTLE MISSOURI RESOURCES", "Little Missouri Res. LP"],
    "Badlands Operating Company": ["BADLANDS OPERATING CO", "Badlands Operating Co."],
    "Williston Basin Exploration LP": ["WILLISTON BASIN EXPLORATION", "Williston Basin Expl LP"],
    "Red River Oil Co": ["RED RIVER OIL COMPANY", "Red River Oil Co."],
    "Coteau Hydrocarbons LLC": ["COTEAU HYDROCARBONS, LLC", "Coteau Hydrocarbon LLC"],
    "Three Forks Production Co": ["THREE FORKS PRODUCTION COMPANY", "3 Forks Production Co"],
}


def test_operator_spellings_resolve_to_their_canonical_operator():
    known: dict[str, int] = {}
    ids: dict[str, int] = {}
    names = list(SPELLINGS) + [v for vs in SPELLINGS.values() for v in vs]
    for raw in names:  # same loop shape as resolve_operators, minus the database
        key = operator_key(raw)
        op_id = best_match(key, known)
        if op_id is None:
            op_id = len(set(known.values())) + 1
        known[key] = ids[raw] = op_id

    assert len(set(ids.values())) == len(SPELLINGS)
    for canonical, variants in SPELLINGS.items():
        assert {ids[v] for v in variants} == {ids[canonical]}, canonical


def test_format_api_accepts_both_forms_and_rejects_short():
    assert format_api("33053012340000") == format_api("33-053-01234-00-00")
    # many states publish 10 digits: the original wellbore's -00-00 is implied
    assert format_api("05-123-45678") == "05-123-45678-00-00"
    for raw in ("330530123", "330530123400"):
        with pytest.raises(ValueError, match="unexpected API length"):
            format_api(raw)
