"""Generate question -> SQL pairs for the text-to-SQL LoRA (Phase 3).

    python -m ml.finetune.make_sql_dataset

Each template is one question shape: a few phrasings and one target SQL (or NO_SQL), filled
with counties, years, operators, metrics and so on. Every target is checked with the
production guards (clean_sql, invented_filters) and run as radar_ro; targets that return
nothing useful on the local data are dropped. Splits are by template, so test questions
are shapes the model never trained on.
"""

from __future__ import annotations

import json
import random
from datetime import date
from pathlib import Path

from api.router import COUNTIES, NO_SQL, data_ranges, run_readonly, sql_prompt
from ml.finetune.validate_dataset import EVAL_QUESTIONS, SPLITS, check_splits

ROOT = Path(__file__).resolve().parent
SEED = 42
TODAY = date(2026, 11, 19)  # fixed so the files regenerate identically; "last year" = 2025
RATIOS = (0.70, 0.15)  # train, valid; test gets the rest

OPERATORS = [  # (how a question names it, the ILIKE fragment the SQL matches)
    ("Coteau Hydrocarbons", "coteau"),
    ("Red River Oil", "red river"),
    ("Badlands Operating", "badlands"),
    ("Prairie Ridge Energy", "prairie ridge"),
    ("Three Forks Production", "three forks production"),
    ("Little Missouri Resources", "little missouri"),
    ("Williston Basin Exploration", "williston basin"),
    ("Northern Plains Petroleum", "northern plains"),
]
STATUSES = [
    ("active", "Active"),
    ("inactive", "Inactive"),
    ("permitted", "Permitted"),
    ("confidential", "Confidential"),
    ("plugged", "Plugged & Abandoned"),
    ("plugged and abandoned", "Plugged & Abandoned"),
]
METRICS = [("oil", "oil_bbl"), ("gas", "gas_mcf"), ("water", "water_bbl")]
FIELDS = ["Sanish", "Parshall", "Antelope", "Blue Buttes", "Killdeer", "Charlson", "Banks"]
FIELDS += ["Alger", "Tyrone", "Williston", "Keene", "Little Knife"]
EIA_MONTHS = [date(2024 + (8 + i) // 12, (8 + i) % 12 + 1, 1) for i in range(24)]  # 2024-09..

DETAILS = (  # the columns the production prompt's newest-well example returns for one well
    "SELECT w.well_name, w.api_number, o.canonical_name AS operator, w.county_code, "
    "w.field_name, w.formation, {extra}w.total_depth_ft, w.tvd_ft FROM wells w "
    "JOIN operators o ON o.id = w.operator_id"
)
PROD = "FROM production_monthly p JOIN wells w ON w.api_number = p.api_number"
PROD_OP = PROD + " JOIN operators o ON o.id = w.operator_id"
IN_YEAR = "p.production_month >= '{y}-01-01' AND p.production_month < '{y1}-01-01'"
LAST_MONTHS = "p.production_month > (SELECT MAX(production_month) FROM production_monthly)"
EIA = "FROM eia_crude_production_monthly e WHERE e.area_code = 'SND'"


def T(tid, phrasings, sql, n=12, avoid=None):
    """One template. `avoid`: slot values that would come too close to an evaluation question."""
    return {"id": tid, "phrasings": phrasings, "sql": sql, "n": n, "avoid": avoid or {}}


TEMPLATES = [
    # ---- wells: counts
    T(
        "count_wells_county",
        [
            "How many wells are in {county} County?",
            "How many wells does {county} County have?",
            "Count the wells in {county} County.",
            "What is the number of wells in {county} County?",
        ],
        "SELECT COUNT(*) AS wells FROM wells w WHERE w.county_code = '{code}'",
    ),
    T(
        "count_wells_status",
        [
            "How many {status_word} wells are there?",
            "How many wells are {status_word}?",
            "Count all {status_word} wells.",
            "What is the total number of {status_word} wells?",
        ],
        "SELECT COUNT(*) AS wells FROM wells w WHERE w.status = '{status}'",
    ),
    T(
        "count_wells_county_status",
        [
            "How many {status_word} wells are in {county} County?",
            "How many wells in {county} County are {status_word}?",
            "Count the {status_word} wells in {county} County.",
        ],
        "SELECT COUNT(*) AS wells FROM wells w WHERE w.county_code = '{code}' "
        "AND w.status = '{status}'",
    ),
    T(
        "count_wells_formation_county",
        [
            "How many {form} wells are in {county} County?",
            "How many wells in {county} County target the {form}?",
            "Count the {county} County wells in the {form} formation.",
        ],
        "SELECT COUNT(*) AS wells FROM wells w WHERE w.formation = '{form}' "
        "AND w.county_code = '{code}'",
    ),
    T(
        "count_spud_year",
        [
            "How many wells were spudded in {y}?",
            "How many wells were drilled in {y}?",
            "How many new wells were spud during {y}?",
            "What was the number of wells spudded in {y}?",
        ],
        "SELECT COUNT(*) AS wells_spudded FROM wells w WHERE w.spud_date >= '{y}-01-01' "
        "AND w.spud_date < '{y1}-01-01'",
    ),
    T(
        "count_spud_county_year",
        [
            "How many wells were drilled in {county} County in {y}?",
            "How many {county} County wells were spudded in {y}?",
            "In {y}, how many wells were spud in {county} County?",
        ],
        "SELECT COUNT(*) AS wells_spudded FROM wells w WHERE w.county_code = '{code}' "
        "AND w.spud_date >= '{y}-01-01' AND w.spud_date < '{y1}-01-01'",
    ),
    T(
        "count_spud_operator_span",
        [
            "How many wells did {op} spud between {y} and {y2}?",
            "How many wells did {op} drill from {y} through {y2}?",
            "From {y} to {y2}, how many wells did {op} spud?",
        ],
        "SELECT COUNT(*) AS wells_spudded FROM wells w JOIN operators o ON o.id = w.operator_id "
        "WHERE o.canonical_name ILIKE '%{frag}%' AND w.spud_date >= '{y}-01-01' "
        "AND w.spud_date < '{y3}-01-01'",
    ),
    T(
        "count_spud_last_year",
        [
            "How many wells were spudded last year?",
            "How many wells were drilled last year?",
            "How many wells were spud in the past calendar year?",
        ],
        "SELECT COUNT(*) AS wells_spudded FROM wells w WHERE w.spud_date >= '{ly}-01-01' "
        "AND w.spud_date < '{ty}-01-01'",
    ),
    T(
        "wells_in_field",
        [
            "How many wells are in the {field} field?",
            "How many wells does the {field} field have?",
            "Count the wells in {field} field.",
        ],
        "SELECT COUNT(*) AS wells FROM wells w WHERE w.field_name = '{field}'",
    ),
    # ---- wells: breakdowns and rankings
    T(
        "wells_per_county",
        [
            "How many wells does each county have?",
            "Count wells by county.",
            "Show the number of wells in every county.",
            "Give me a well count for each county.",
        ],
        "SELECT w.county_code, COUNT(*) AS wells FROM wells w GROUP BY w.county_code "
        "ORDER BY wells DESC",
    ),
    T(
        "wells_per_operator_formation",
        [
            "How many {form} wells does each operator have?",
            "Count {form} wells by operator.",
            "Break down the {form} wells by operator.",
        ],
        "SELECT o.canonical_name AS operator, COUNT(*) AS wells FROM wells w "
        "JOIN operators o ON o.id = w.operator_id WHERE w.formation = '{form}' "
        "GROUP BY o.canonical_name ORDER BY wells DESC",
    ),
    T(
        "wells_per_status_operator",
        [
            "Break down {op}'s wells by status.",
            "How many wells does {op} have in each status?",
            "Show {op}'s well count per status.",
        ],
        "SELECT w.status, COUNT(*) AS wells FROM wells w JOIN operators o ON o.id = w.operator_id "
        "WHERE o.canonical_name ILIKE '%{frag}%' GROUP BY w.status ORDER BY wells DESC",
    ),
    T(
        "top_operators_wells",
        [
            "Which {n} operators have the most wells?",
            "List the top {n} operators by number of wells.",
            "Who are the {n} largest operators by well count?",
        ],
        "SELECT o.canonical_name AS operator, COUNT(*) AS wells FROM wells w "
        "JOIN operators o ON o.id = w.operator_id GROUP BY o.canonical_name "
        "ORDER BY wells DESC LIMIT {n}",
    ),
    T(
        "operator_most_status",
        [
            "Which operator has the most {status_word} wells?",
            "Which operator runs the largest number of {status_word} wells?",
            "Who operates the most {status_word} wells?",
        ],
        "SELECT o.canonical_name AS operator, COUNT(*) AS wells FROM wells w "
        "JOIN operators o ON o.id = w.operator_id WHERE w.status = '{status}' "
        "GROUP BY o.canonical_name ORDER BY wells DESC LIMIT 1",
        avoid={"status": "Plugged & Abandoned"},  # eval: "Which operator has the most plugged..."
    ),
    T(
        "county_most_status",
        [
            "Which county has the most {status_word} wells?",
            "Which county contains the largest number of {status_word} wells?",
            "Where are the most {status_word} wells, by county?",
        ],
        "SELECT w.county_code, COUNT(*) AS wells FROM wells w WHERE w.status = '{status}' "
        "GROUP BY w.county_code ORDER BY wells DESC LIMIT 1",
    ),
    T(
        "operators_in_field",
        [
            "Which operators have wells in the {field} field?",
            "Who operates wells in {field} field?",
            "List the operators with wells in the {field} field.",
        ],
        "SELECT DISTINCT o.canonical_name AS operator FROM wells w "
        "JOIN operators o ON o.id = w.operator_id WHERE w.field_name = '{field}' ORDER BY operator",
    ),
    T(
        "operator_counties",
        [
            "In which counties does {op} have wells?",
            "Which counties does {op} operate in?",
            "List the counties where {op} has wells.",
        ],
        "SELECT DISTINCT w.county_code FROM wells w JOIN operators o ON o.id = w.operator_id "
        "WHERE o.canonical_name ILIKE '%{frag}%' ORDER BY w.county_code",
    ),
    T(
        "list_wells_operator_county",
        [
            "List {op}'s wells in {county} County.",
            "Which wells does {op} operate in {county} County?",
            "Show all {op} wells in {county} County.",
        ],
        "SELECT w.well_name, w.api_number FROM wells w JOIN operators o ON o.id = w.operator_id "
        "WHERE o.canonical_name ILIKE '%{frag}%' AND w.county_code = '{code}' ORDER BY w.well_name",
    ),
    T(
        "permitted_wells_county",
        [
            "Which wells in {county} County are permitted but not yet drilled?",
            "List the permitted wells in {county} County.",
            "Show {county} County wells with Permitted status.",
        ],
        "SELECT w.well_name, w.api_number FROM wells w WHERE w.county_code = '{code}' "
        "AND w.status = 'Permitted' ORDER BY w.well_name",
    ),
    # ---- wells: single-well details, depths, dates
    T(
        "deepest_in_county",
        [
            "What is the deepest well in {county} County?",
            "Which well in {county} County has the greatest total depth?",
            "Which is the longest well in {county} County?",
        ],
        DETAILS.format(extra="") + " WHERE w.county_code = '{code}' "
        "ORDER BY w.total_depth_ft DESC NULLS LAST LIMIT 1",
    ),
    T(
        "deepest_for_operator",
        [
            "What is {op}'s deepest well?",
            "Which {op} well has the greatest measured depth?",
            "Which is the longest well operated by {op}?",
        ],
        DETAILS.format(extra="") + " WHERE o.canonical_name ILIKE '%{frag}%' "
        "ORDER BY w.total_depth_ft DESC NULLS LAST LIMIT 1",
    ),
    T(
        "shallowest_tvd_formation",
        [
            "Which {form} well has the shallowest true vertical depth?",
            "What is the shallowest {form} well by TVD?",
            "Which {form} well has the smallest TVD?",
        ],
        DETAILS.format(extra="") + " WHERE w.formation = '{form}' "
        "ORDER BY w.tvd_ft ASC NULLS LAST LIMIT 1",
    ),
    T(
        "newest_well_operator",
        [
            "What is {op}'s most recently spudded well?",
            "What is the newest well drilled by {op}?",
            "Which well did {op} spud most recently?",
        ],
        DETAILS.format(extra="w.spud_date, ") + " WHERE o.canonical_name ILIKE '%{frag}%' "
        "ORDER BY w.spud_date DESC NULLS LAST LIMIT 1",
    ),
    T(
        "oldest_well_county",
        [
            "What is the oldest well in {county} County?",
            "Which well in {county} County was spudded first?",
            "Which {county} County well has the earliest spud date?",
        ],
        DETAILS.format(extra="w.spud_date, ") + " WHERE w.county_code = '{code}' "
        "ORDER BY w.spud_date ASC NULLS LAST LIMIT 1",
    ),
    T(
        "operator_first_spud",
        [
            "When did {op} spud its first well?",
            "What is the earliest spud date for {op}?",
            "When did {op} drill its first well?",
        ],
        "SELECT MIN(w.spud_date) AS first_spud_date FROM wells w "
        "JOIN operators o ON o.id = w.operator_id WHERE o.canonical_name ILIKE '%{frag}%'",
    ),
    T(
        "avg_depth_formation_county",
        [
            "What is the average total depth of {form} wells in {county} County?",
            "What's the mean measured depth for {form} wells in {county} County?",
            "On average, how deep are {form} wells in {county} County?",
        ],
        "SELECT ROUND(AVG(w.total_depth_ft)) AS avg_total_depth_ft FROM wells w "
        "WHERE w.formation = '{form}' AND w.county_code = '{code}'",
    ),
    T(
        "avg_tvd_by_county",
        [
            "What is the average true vertical depth in each county?",
            "Show the average TVD by county.",
            "Compare the mean true vertical depth of wells across counties.",
        ],
        "SELECT w.county_code, ROUND(AVG(w.tvd_ft)) AS avg_tvd_ft FROM wells w "
        "GROUP BY w.county_code ORDER BY avg_tvd_ft DESC NULLS LAST",
    ),
    # ---- production
    T(
        "total_metric_year",
        [
            "How much {metric} was produced in {y}?",
            "What was total {metric} production in {y}?",
            "What was the total {metric} output for {y}?",
        ],
        "SELECT ROUND(SUM(p.{col})) AS {col} FROM production_monthly p WHERE " + IN_YEAR,
    ),
    T(
        "total_metric_county_year",
        [
            "How much {metric} did {county} County produce in {y}?",
            "What was {county} County's total {metric} production in {y}?",
            "How much {metric} was produced in {county} County during {y}?",
        ],
        f"SELECT ROUND(SUM(p.{{col}})) AS {{col}} {PROD} WHERE w.county_code = '{{code}}' AND "
        + IN_YEAR,
    ),
    T(
        "hybrid_gas_county_year",
        [
            "How much gas did {county} County produce in {y}, and what flaring rules apply?",
            "What do the regulations require for flaring, and how much gas did {county} County "
            "wells produce in {y}?",
            "What are the gas capture requirements and how much gas came from {county} County "
            "in {y}?",
        ],
        f"SELECT ROUND(SUM(p.gas_mcf)) AS gas_mcf {PROD} WHERE w.county_code = '{{code}}' AND "
        + IN_YEAR,
    ),
    T(
        "total_metric_operator_year",
        [
            "How much {metric} did {op} produce in {y}?",
            "What was {op}'s {metric} production in {y}?",
            "How much {metric} came from {op} wells in {y}?",
        ],
        f"SELECT ROUND(SUM(p.{{col}})) AS {{col}} {PROD_OP} "
        "WHERE o.canonical_name ILIKE '%{frag}%' AND " + IN_YEAR,
    ),
    T(
        "top_county_metric_year",
        [
            "Which county had the highest {metric} production in {y}?",
            "What county led {metric} output in {y}?",
            "Which county produced the most {metric} in {y}?",
        ],
        f"SELECT w.county_code, ROUND(SUM(p.{{col}})) AS {{col}} {PROD} WHERE " + IN_YEAR + " "
        "GROUP BY w.county_code ORDER BY {col} DESC LIMIT 1",
        avoid={"metric": "gas", "y": 2024},  # eval: "Which county produced the most gas in 2024?"
    ),
    T(
        "top_operators_metric_year",
        [
            "Which {n} operators produced the most {metric} in {y}?",
            "Rank the top {n} operators by {metric} production in {y}.",
            "Who were the top {n} {metric} producers among operators in {y}?",
        ],
        f"SELECT o.canonical_name AS operator, ROUND(SUM(p.{{col}})) AS {{col}} {PROD_OP} WHERE "
        + IN_YEAR
        + " GROUP BY o.canonical_name ORDER BY {col} DESC LIMIT {n}",
    ),
    T(
        "top_wells_metric_year",
        [
            "Which {n} wells produced the most {metric} in {y}?",
            "List the top {n} wells by {metric} production in {y}.",
            "What were the {n} highest {metric} producing wells in {y}?",
        ],
        f"SELECT w.well_name, w.api_number, ROUND(SUM(p.{{col}})) AS {{col}} {PROD} WHERE "
        + IN_YEAR
        + " GROUP BY w.well_name, w.api_number ORDER BY {col} DESC LIMIT {n}",
    ),
    T(
        "top_fields_metric_year",
        [
            "Which {n} fields produced the most {metric} in {y}?",
            "Rank the top {n} oil fields by {metric} production in {y}.",
            "What were the {n} biggest fields for {metric} output in {y}?",
        ],
        f"SELECT w.field_name, ROUND(SUM(p.{{col}})) AS {{col}} {PROD} WHERE "
        + IN_YEAR
        + " GROUP BY w.field_name ORDER BY {col} DESC LIMIT {n}",
    ),
    T(
        "prod_by_formation_year",
        [
            "How much {metric} came from each formation in {y}?",
            "Compare {metric} production of Bakken and Three Forks wells in {y}.",
            "Show {y} {metric} production by formation.",
        ],
        f"SELECT w.formation, ROUND(SUM(p.{{col}})) AS {{col}} {PROD} WHERE "
        + IN_YEAR
        + " GROUP BY w.formation ORDER BY {col} DESC",
    ),
    T(
        "monthly_county_year",
        [
            "Show monthly {metric} production in {county} County for {y}.",
            "What was {county} County's {metric} production each month in {y}?",
            "Give the month-by-month {metric} output of {county} County in {y}.",
        ],
        f"SELECT p.production_month, ROUND(SUM(p.{{col}})) AS {{col}} {PROD} "
        "WHERE w.county_code = '{code}' AND "
        + IN_YEAR
        + " GROUP BY p.production_month ORDER BY p.production_month",
    ),
    T(
        "annual_operator",
        [
            "What was {op}'s {metric} production by year?",
            "Show {op}'s annual {metric} output.",
            "How much {metric} did {op} produce each year?",
        ],
        "SELECT EXTRACT(YEAR FROM p.production_month)::int AS year, "
        f"ROUND(SUM(p.{{col}})) AS {{col}} {PROD_OP} WHERE o.canonical_name ILIKE '%{{frag}}%' "
        "GROUP BY year ORDER BY year",
    ),
    T(
        "latest_month_metric",
        [
            "How much {metric} did all wells produce in the latest month?",
            "What was total {metric} production in the most recent month of well data?",
            "What was the total {metric} output in the latest reported month?",
        ],
        "SELECT ROUND(SUM(p.{col})) AS {col} FROM production_monthly p "
        "WHERE p.production_month = (SELECT MAX(production_month) FROM production_monthly)",
    ),
    T(
        "last_months_county",
        [
            "How much {metric} did {county} County produce in the last {m} months?",
            "What was {county} County's {metric} production over the most recent {m} months?",
            "Total {metric} from {county} County wells in the past {m} months of data?",
        ],
        f"SELECT ROUND(SUM(p.{{col}})) AS {{col}} {PROD} WHERE w.county_code = '{{code}}' "
        f"AND {LAST_MONTHS} - INTERVAL '{{m}} months'",
    ),
    # ---- permits
    T(
        "permits_year",
        [
            "How many permits were filed in {y}?",
            "How many drilling permits were filed during {y}?",
            "Count the permits filed in {y}.",
        ],
        "SELECT COUNT(*) AS permits_filed FROM permits pe WHERE pe.filed_date >= '{y}-01-01' "
        "AND pe.filed_date < '{y1}-01-01'",
    ),
    T(
        "permits_county_year",
        [
            "How many permits were filed in {county} County in {y}?",
            "How many drilling permits did {county} County see in {y}?",
            "In {y}, how many permits were filed for {county} County?",
        ],
        "SELECT COUNT(*) AS permits_filed FROM permits pe WHERE pe.county = '{county}' "
        "AND pe.filed_date >= '{y}-01-01' AND pe.filed_date < '{y1}-01-01'",
    ),
    T(
        "permits_operator_year",
        [
            "How many permits did {op} file in {y}?",
            "How many drilling permits did {op} file during {y}?",
            "In {y}, how many permits were filed by {op}?",
        ],
        "SELECT COUNT(*) AS permits_filed FROM permits pe JOIN operators o "
        "ON o.id = pe.operator_id WHERE o.canonical_name ILIKE '%{frag}%' "
        "AND pe.filed_date >= '{y}-01-01' AND pe.filed_date < '{y1}-01-01'",
    ),
    T(
        "permits_per_county_year",
        [
            "How many permits were filed in each county in {y}?",
            "Break down {y} permit filings by county.",
            "Show the permits filed per county in {y}.",
        ],
        "SELECT pe.county, COUNT(*) AS permits_filed FROM permits pe "
        "WHERE pe.filed_date >= '{y}-01-01' AND pe.filed_date < '{y1}-01-01' "
        "GROUP BY pe.county ORDER BY permits_filed DESC",
    ),
    T(
        "permit_approval_days_county",
        [
            "On average, how many days did permit approval take in {county} County?",
            "What is the average time from filing to approval for permits in {county} County?",
            "How long do permits in {county} County take to get approved, on average?",
        ],
        "SELECT ROUND(AVG(pe.approved_date - pe.filed_date)) AS avg_days_to_approval "
        "FROM permits pe WHERE pe.county = '{county}'",
    ),
    T(
        "permits_last_year",
        [
            "How many permits were filed last year?",
            "How many drilling permits were filed in the last calendar year?",
            "Count last year's permit filings.",
        ],
        "SELECT COUNT(*) AS permits_filed FROM permits pe WHERE pe.filed_date >= '{ly}-01-01' "
        "AND pe.filed_date < '{ty}-01-01'",
    ),
    # ---- EIA statewide totals
    T(
        "eia_month",
        [
            "What was North Dakota's crude oil production in {month_name}?",
            "How much crude did North Dakota produce in {month_name} according to EIA?",
            "What was the official statewide oil output for {month_name}?",
        ],
        f"SELECT e.oil_mbbl {EIA} AND e.production_month = '{{mdate}}'",
    ),
    T(
        "eia_last_months",
        [
            "Show North Dakota's statewide crude production for the last {m} months.",
            "What were EIA's monthly North Dakota oil totals over the most recent {m} months?",
            "List the official statewide oil output for each of the past {m} months.",
        ],
        f"SELECT e.production_month, e.oil_mbbl {EIA} AND e.production_month > "
        "(SELECT MAX(production_month) FROM eia_crude_production_monthly) "
        "- INTERVAL '{m} months' ORDER BY e.production_month",
    ),
    T(
        "eia_peak_month",
        [
            "Which month had the highest North Dakota crude production according to EIA?",
            "When did statewide oil output peak in the EIA data?",
            "What was the best month for North Dakota crude production per EIA?",
        ],
        f"SELECT e.production_month, e.oil_mbbl {EIA} ORDER BY e.oil_mbbl DESC LIMIT 1",
    ),
    T(
        "eia_year_total",
        [
            "What was North Dakota's total crude production in {ey} according to EIA?",
            "How much crude oil did North Dakota produce in {ey}, per the EIA figures?",
            "What is the statewide EIA crude total for {ey}?",
        ],
        f"SELECT ROUND(SUM(e.oil_mbbl)) AS oil_mbbl {EIA} AND e.production_month >= "
        "'{ey}-01-01' AND e.production_month < '{ey1}-01-01'",
    ),
    # ---- questions the tables cannot answer
    T(
        "nosql_cost",
        [
            "What is the average drilling cost of a well in {county} County?",
            "How much does it cost to drill a {form} well?",
            "What did {op} spend on drilling in {y}?",
        ],
        NO_SQL,
        n=8,
    ),
    T(
        "nosql_royalties",
        [
            "How much did {op} pay in royalties in {y}?",
            "What royalty rate does {op} pay landowners?",
            "What were total royalty payments in {county} County in {y}?",
        ],
        NO_SQL,
        n=8,
    ),
    T(
        "nosql_prices",
        [
            "What was the price of oil in {y}?",
            "What was the average WTI price in {y}?",
            "How much was natural gas selling for in {y}?",
        ],
        NO_SQL,
        n=8,
    ),
    T(
        "nosql_company",
        [
            "How many employees does {op} have?",
            "Who is the CEO of {op}?",
            "Where is {op} headquartered?",
        ],
        NO_SQL,
        n=8,
    ),
    T(
        "nosql_flared_volume",
        [
            "How much gas was flared in {county} County in {y}?",
            "What percentage of its gas did {op} flare in {y}?",
            "Which operator flared the most gas in {y}?",
        ],
        NO_SQL,
        n=8,
    ),
    T(
        "nosql_rigs",
        [
            "How many drilling rigs are running in {county} County?",
            "How many rigs did {op} operate in {y}?",
            "What was the rig count in North Dakota in {y}?",
        ],
        NO_SQL,
        n=8,
    ),
    T(
        "nosql_emissions",
        [
            "How much CO2 did {op} emit in {y}?",
            "What were methane emissions in {county} County in {y}?",
            "Which county had the highest greenhouse gas emissions in {y}?",
        ],
        NO_SQL,
        n=8,
    ),
    T(
        "nosql_reserves",
        [
            "What are {op}'s proved reserves?",
            "How many barrels of reserves remain in the {field} field?",
            "What is the estimated ultimate recovery of {form} wells in {county} County?",
        ],
        NO_SQL,
        n=8,
    ),
    T(
        "nosql_completions",
        [
            "How many frac stages did {op} use in {y}?",
            "How much sand was pumped per well in {county} County?",
            "What is the average lateral length of {form} wells?",
        ],
        NO_SQL,
        n=8,
    ),
    T(
        "nosql_incidents",
        [
            "How many oil spills happened in {county} County in {y}?",
            "How many violations did {op} receive in {y}?",
            "How many pipeline leaks were reported in {county} County in {y}?",
        ],
        NO_SQL,
        n=8,
    ),
]


def sample_slots(rng: random.Random) -> dict:
    """Values for every placeholder; each template uses the ones it names."""
    code, county = rng.choice(sorted(COUNTIES.items()))
    op, frag = rng.choice(OPERATORS)
    status_word, status = rng.choice(STATUSES)
    metric, col = rng.choice(METRICS)
    y = rng.randint(2011, 2025)
    y2 = min(y + rng.randint(1, 3), 2025)
    mdate = rng.choice(EIA_MONTHS)
    ey = rng.choice([2024, 2025, 2026])
    return {
        **{"code": code, "county": county, "op": op, "frag": frag},
        **{"status_word": status_word, "status": status, "metric": metric, "col": col},
        **{"y": y, "y1": y + 1, "y2": y2, "y3": y2 + 1, "ey": ey, "ey1": ey + 1},
        **{"ly": TODAY.year - 1, "ty": TODAY.year, "mdate": mdate.isoformat()},
        "month_name": mdate.strftime("%B %Y"),
        "form": rng.choice(["Bakken", "Three Forks"]),
        "field": rng.choice(FIELDS),
        "n": rng.choice([3, 5, 10]),
        "m": rng.choice([3, 6, 12]),
    }


def build_examples(ranges: dict, seed: int = SEED) -> list[dict]:
    """Every template filled n times (fewer when its phrasings run out), deduplicated."""
    rng = random.Random(seed)
    evals = {q.lower() for q in EVAL_QUESTIONS}
    seen: set[str] = set()
    examples = []
    for t in TEMPLATES:
        got = 0
        for _ in range(t["n"] * 5):  # attempts; templates without slots stop early via `seen`
            if got == t["n"]:
                break
            slots = sample_slots(rng)
            question = rng.choice(t["phrasings"]).format(**slots)
            avoided = t["avoid"] and all(slots[k] == v for k, v in t["avoid"].items())
            if question in seen or question.lower() in evals or avoided:
                continue
            seen.add(question)
            got += 1
            sql = t["sql"].format(**slots)
            examples.append(
                {
                    "template": t["id"],
                    "question": question,
                    "messages": [
                        {"role": "user", "content": sql_prompt(question, ranges, TODAY)},
                        {"role": "assistant", "content": sql},
                    ],
                }
            )
    return examples


def informative(sql: str) -> bool:
    """False when a target returns no rows or only NULLs: any wrong query would match it."""
    _, rows = run_readonly(sql)
    return any(v is not None for r in rows for v in r)


def split_by_template(examples: list[dict], seed: int = SEED) -> dict[str, list[dict]]:
    """70/15/15 by example count, but whole templates go to one split. SQL and NO_SQL
    templates are split separately so every split has both kinds."""
    splits: dict[str, list[dict]] = {s: [] for s in SPLITS}
    rng = random.Random(seed)
    for no_sql in (False, True):
        group = [e for e in examples if (e["messages"][1]["content"] == NO_SQL) == no_sql]
        ids = sorted({e["template"] for e in group})
        rng.shuffle(ids)
        done = 0
        for tid in ids:
            rows = [e for e in group if e["template"] == tid]
            share = done / len(group)
            split = "train" if share < RATIOS[0] else "valid" if share < sum(RATIOS) else "test"
            splits[split] += rows
            done += len(rows)
    return splits


def main() -> int:
    examples = build_examples(data_ranges())
    targets = [e["messages"][1]["content"] for e in examples]
    kept = [e for e, t in zip(examples, targets, strict=True) if t == NO_SQL or informative(t)]
    print(f"{len(examples)} generated, {len(examples) - len(kept)} dropped (empty result)")
    splits = split_by_template(kept)
    if errors := check_splits(splits, run=True):
        print("\n".join(errors))
        return 1
    for name, rows in splits.items():
        with (ROOT / f"{name}.jsonl").open("w", encoding="utf-8", newline="\n") as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        n_templates = len({r["template"] for r in rows})
        print(f"{name}.jsonl: {len(rows)} examples from {n_templates} templates")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
