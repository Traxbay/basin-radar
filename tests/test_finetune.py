from datetime import date
from decimal import Decimal

from api.router import NO_SQL
from ml.finetune.eval_sql import results_match, score, zero_shot
from ml.finetune.make_sql_dataset import build_examples, split_by_template
from ml.finetune.validate_dataset import EVAL_QUESTIONS, SPLITS, check_splits, load

RANGES = {
    "first": date(2010, 4, 1),
    "last": date(2025, 12, 1),
    "eia_first": date(2024, 9, 1),
    "eia_last": date(2026, 8, 1),
}


def test_generator_is_deterministic_and_passes_the_guards():
    examples = build_examples(RANGES)
    assert examples == build_examples(RANGES)
    assert 300 <= len(examples) <= 800
    assert not {e["question"] for e in examples} & set(EVAL_QUESTIONS)
    splits = split_by_template(examples)
    assert check_splits(splits) == []  # clean_sql + invented_filters, no leaks
    for rows in splits.values():  # both kinds of target in every split
        assert {r["messages"][1]["content"] == NO_SQL for r in rows} == {True, False}
    share = len(splits["train"]) / len(examples)
    assert 0.6 < share < 0.8


def test_committed_splits_are_valid():
    assert check_splits({s: load(s) for s in SPLITS}) == []


def test_check_splits_catches_leaks_and_bad_targets():
    ex = build_examples(RANGES)[0]
    leaked = {"train": [ex], "valid": [dict(ex, question="other")], "test": []}
    errors = "\n".join(check_splits(leaked))
    assert "in both train and valid" in errors
    assert "test: empty" in errors
    bad = dict(ex, messages=[ex["messages"][0], {"role": "assistant", "content": "DROP TABLE x"}])
    assert "target rejected" in check_splits({"train": [bad]})[0]
    asked = dict(ex, question=EVAL_QUESTIONS[0])
    assert any("evaluation question" in e for e in check_splits({"train": [asked]}))


def test_results_match_ignores_row_order_and_extra_columns():
    gold = [("053", Decimal("10.00")), ("061", Decimal("7"))]
    assert results_match(gold, [("061", 7.0), ("053", 10)])
    assert results_match(gold, [("Some Op", "061", 7), ("Other", "053", 10)])
    assert not results_match(gold, [("053", 10)])  # missing row
    assert not results_match(gold, [("053", 7), ("061", 10)])  # values paired wrongly
    assert results_match([(date(2025, 1, 1),)], [("2025-01-01",)])


def test_score_no_sql_without_database():
    assert score("q", NO_SQL, "NO_SQL")["correct"]
    r = score("q", "SELECT 1", "NO_SQL")
    assert not r["correct"] and r["valid"] is False


def test_zero_shot_prompt_drops_only_the_examples():
    prompt = load("test")[0]["messages"][0]["content"]
    zs = zero_shot(prompt)
    assert "Examples:" in prompt and "Examples:" not in zs and "SQL: SELECT" not in zs
    assert zs.startswith(prompt[:200]) and zs.endswith(prompt[prompt.rindex("Question: ") :])
