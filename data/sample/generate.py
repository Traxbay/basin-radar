"""Generate dummy North Dakota (Bakken) data shaped like NDIC exports.

All operators, leases and URLs are fictional. Output is deterministic (fixed seed).
Run from the repo root:  python data/sample/generate.py
Writes wells.csv, permits.csv and production_monthly.csv next to this file.
"""

import csv
import random
from datetime import date, timedelta
from pathlib import Path

SEED = 33
N_WELLS = 400
LAST_MONTH = date(2025, 12, 1)  # last reported production month
OUT = Path(__file__).parent

# NDIC county code -> (name, approx centroid lat, lon, weight)
COUNTIES = {
    "053": ("McKenzie", 47.74, -103.40, 30),
    "105": ("Williams", 48.34, -103.48, 20),
    "061": ("Mountrail", 48.20, -102.36, 18),
    "025": ("Dunn", 47.36, -102.62, 14),
    "023": ("Divide", 48.82, -103.49, 6),
    "013": ("Burke", 48.79, -102.52, 5),
    "007": ("Billings", 47.02, -103.38, 4),
    "089": ("Stark", 46.81, -102.66, 3),
}

# county code -> oil fields named in NDIC filings (real field names; the wells are fictional)
FIELDS = {
    "053": ["Blue Buttes", "Antelope", "Banks", "Keene", "Charlson"],
    "105": ["Alger", "Tyrone", "Stony Creek", "Truax", "Williston"],
    "061": ["Sanish", "Parshall", "Van Hook", "Alger", "Ross"],
    "025": ["Killdeer", "Little Knife", "Murphy Creek", "Werner", "Dimmick Lake"],
    "023": ["Ambrose", "Fortuna", "Stoneview", "Colgan", "Writing Rock"],
    "013": ["Lignite", "Portal", "Black Slough", "Rennie Lake", "Woburn"],
    "007": ["Fryburg", "Bullsnake", "Tree Top", "Medora", "Elkhorn Ranch"],
    "089": ["Dickinson", "Gaylord", "Zenith", "Schefield", "Jim Creek"],
}
# Bakken/Three Forks target depth (true vertical feet) is shallower at the basin edges
BASE_TVD_FT = {
    "053": 10900,
    "105": 10700,
    "061": 10200,
    "025": 10600,
    "023": 9300,
    "013": 9100,
    "007": 10100,
    "089": 9900,
}

# canonical name -> spellings seen in filings (exercise entity resolution)
OPERATORS = {
    "Prairie Ridge Energy LLC": ["PRAIRIE RIDGE ENERGY LLC", "Prairie Ridge Energy, L.L.C."],
    "Northern Plains Petroleum Inc": ["NORTHERN PLAINS PETROLEUM, INC.", "N. Plains Petroleum"],
    "Little Missouri Resources LP": ["LITTLE MISSOURI RESOURCES", "Little Missouri Res. LP"],
    "Badlands Operating Company": ["BADLANDS OPERATING CO", "Badlands Operating Co."],
    "Williston Basin Exploration LP": ["WILLISTON BASIN EXPLORATION", "Williston Basin Expl LP"],
    "Red River Oil Co": ["RED RIVER OIL COMPANY", "Red River Oil Co."],
    "Coteau Hydrocarbons LLC": ["COTEAU HYDROCARBONS, LLC", "Coteau Hydrocarbon LLC"],
    "Three Forks Production Co": ["THREE FORKS PRODUCTION COMPANY", "3 Forks Production Co"],
}

LEASES = [
    "Halvorson",
    "Lindvig",
    "Ostby",
    "Bergstrom",
    "Kjelstad",
    "Nygaard",
    "Solberg",
    "Thorson",
    "Rolfsrud",
    "Haugen",
    "Skaar",
    "Engebretson",
    "Fossum",
    "Dahl",
    "Brekke",
    "Lunde",
    "Moen",
    "Rasmusson",
    "Tveit",
    "Vangsness",
    "Aamodt",
    "Hovde",
    "Sandvik",
    "Strand",
]


def operator_spelling(rng: random.Random, canonical: str) -> str:
    return rng.choice(OPERATORS[canonical]) if rng.random() < 0.2 else canonical


def dashed(api: str) -> str:
    return f"{api[:2]}-{api[2:5]}-{api[5:10]}-{api[10:12]}-{api[12:]}"


def month_add(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    return date(d.year + y, m + 1, 1)


def days_in(d: date) -> int:
    return (month_add(d, 1) - d).days


def make_wells(rng: random.Random) -> list[dict]:
    wells = []
    seqs = rng.sample(range(15000, 42000), N_WELLS)
    span = (date(2025, 11, 30) - date(2010, 1, 1)).days
    for seq in seqs:
        code = rng.choices(list(COUNTIES), weights=[c[3] for c in COUNTIES.values()])[0]
        name, lat, lon, _ = COUNTIES[code]
        spud = date(2010, 1, 1) + timedelta(days=rng.randrange(span))
        roll = rng.random()
        if roll < 0.05:
            status, spud, end = "Permitted", None, None
        elif spud > date(2025, 6, 1):
            status, end = "Confidential", None  # NDIC holds new wells confidential ~6 months
        elif roll < 0.13 and spud < date(2021, 1, 1):
            status, end = "Plugged & Abandoned", spud + timedelta(days=rng.randint(1100, 3000))
        elif roll < 0.20:
            status, end = "Inactive", LAST_MONTH - timedelta(days=rng.randint(400, 1500))
        else:
            status, end = "Active", None
        if end and end >= LAST_MONTH:
            status, end = "Active", None
        api = f"33{code}{seq:05d}0000"
        wells.append(
            {
                "api": api,
                "api_display": dashed(api) if rng.random() < 0.7 else api,
                "name": f"{rng.choice(LEASES)} {rng.randint(1, 8)}-{rng.randint(1, 36)}H",
                "operator": rng.choice(list(OPERATORS)),
                "county": name,
                "county_code": code,
                "spud": spud,
                "status": status,
                "end": end,
                "lat": round(lat + rng.uniform(-0.2, 0.2), 5),
                "lon": round(lon + rng.uniform(-0.3, 0.3), 5),
            }
        )
    return wells


def add_completion(wells: list[dict]) -> None:
    """Field, formation and depths. A separate RNG per well, so adding these columns left every
    earlier number (production, permits, spud dates) unchanged.
    """
    for w in wells:
        rng = random.Random(f"{SEED}-completion-{w['api']}")
        w["field"] = rng.choice(FIELDS[w["county_code"]])
        w["formation"] = "Three Forks" if rng.random() < 0.3 else "Bakken"
        if w["spud"] is None:  # permitted, not yet drilled
            w["tvd"] = w["md"] = None
            continue
        tvd = BASE_TVD_FT[w["county_code"]] + rng.randint(-250, 250)
        tvd += 60 if w["formation"] == "Three Forks" else 0  # sits just below the Bakken
        lateral = rng.choice([4800, 9800, 9800, 9800, 14800]) + rng.randint(-300, 300)  # 1-3 mi
        w["tvd"], w["md"] = tvd, tvd + 900 + lateral  # ~900 ft drilling the curve


COMPLETION_HEADERS = ["Field", "Formation", "Total Depth (ft)", "TVD (ft)"]


def completion(w: dict) -> list:
    return [w["field"], w["formation"], w["md"] or "", w["tvd"] or ""]


def write_wells(rng: random.Random, wells: list[dict]) -> None:
    rows = [
        [
            w["api_display"],
            w["name"],
            operator_spelling(rng, w["operator"]),
            w["county"],
            w["county_code"],
            w["spud"] or "",
            w["status"],
            w["lat"],
            w["lon"],
            *completion(w),
        ]
        for w in wells
    ]
    # a few exact re-listings with the other API format: loaders must de-duplicate
    for w in rng.sample(wells, 5):
        alt = w["api"] if "-" in w["api_display"] else dashed(w["api"])
        rows.append(
            [
                alt,
                w["name"],
                w["operator"],
                w["county"],
                w["county_code"],
                w["spud"] or "",
                w["status"],
                w["lat"],
                w["lon"],
                *completion(w),
            ]
        )
    with open(OUT / "wells.csv", "w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(
            [
                "API No",
                "Well Name",
                "Operator",
                "County",
                "County Code",
                "Spud Date",
                "Status",
                "Latitude",
                "Longitude",
                *COMPLETION_HEADERS,
            ]
        )
        out.writerows(rows)


def write_permits(rng: random.Random, wells: list[dict]) -> None:
    file_nos = rng.sample(range(18000, 42000), len(wells))
    with open(OUT / "permits.csv", "w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(
            [
                "Permit Number",
                "API No",
                "Operator",
                "County",
                "Filed Date",
                "Approved Date",
                "Source URL",
            ]
        )
        for w, no in zip(wells, file_nos, strict=True):
            if w["spud"]:
                approved = w["spud"] - timedelta(days=rng.randint(5, 90))
                filed = approved - timedelta(days=rng.randint(7, 45))
            else:  # permitted, not yet drilled; some still awaiting approval
                filed = date(2025, 7, 1) + timedelta(days=rng.randint(0, 150))
                approved = filed + timedelta(days=rng.randint(7, 45)) if rng.random() < 0.6 else ""
            out.writerow(
                [
                    no,
                    w["api"],
                    operator_spelling(rng, w["operator"]),
                    w["county"],
                    filed,
                    approved,
                    f"https://example.invalid/ndic/permits/{no}",
                ]
            )


def write_production(rng: random.Random, wells: list[dict]) -> int:
    n = 0
    with open(OUT / "production_monthly.csv", "w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(
            ["API No", "Production Month", "Oil (BBL)", "Gas (MCF)", "Water (BBL)", "Days On"]
        )
        for w in wells:
            if w["status"] in ("Permitted", "Confidential"):
                continue
            # Arps hyperbolic decline, typical Bakken shape
            qi = rng.lognormvariate(6.5, 0.35)  # initial oil rate, bbl/day (~650)
            di = rng.uniform(1.5, 3.0)  # initial nominal decline, 1/yr
            b = rng.uniform(0.9, 1.4)
            gor0 = rng.uniform(1.2, 2.0)  # mcf/bbl
            wor0 = rng.uniform(0.8, 1.5)  # water/oil ratio
            first = month_add(w["spud"].replace(day=1), rng.randint(2, 4))
            last = w["end"].replace(day=1) if w["end"] else LAST_MONTH
            month, i = first, 0
            while month <= last:
                t = i / 12
                rate = qi / (1 + b * di * t) ** (1 / b)
                dim = days_in(month)
                r = rng.random()
                days = (
                    rng.randint(5, 28)
                    if i == 0
                    else 0
                    if r < 0.02
                    else rng.randint(15, dim - 1)
                    if r < 0.12
                    else dim
                )
                oil = rate * days * rng.uniform(0.9, 1.1)
                gas = oil * gor0 * (1.03**t) * rng.uniform(0.9, 1.1)
                water = oil * wor0 * (1.08**t) * rng.uniform(0.85, 1.15)
                out.writerow([w["api"], month, f"{oil:.2f}", f"{gas:.2f}", f"{water:.2f}", days])
                n += 1
                month, i = month_add(month, 1), i + 1
    return n


def main() -> None:
    rng = random.Random(SEED)
    wells = make_wells(rng)
    add_completion(wells)
    write_wells(rng, wells)
    write_permits(rng, wells)
    n = write_production(rng, wells)
    print(f"wrote {len(wells)} wells, {len(wells)} permits, {n} production rows")


if __name__ == "__main__":
    main()
