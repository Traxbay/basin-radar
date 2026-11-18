# Supervised LoRA data preparation

This directory starts the data-preparation part of supervised LoRA. It does **not**
install training packages, start a training job, or change the production Ollama model.

## Dataset shape

`train.jsonl` and `eval.jsonl` are JSONL files in the conversational format accepted by
TRL's SFT trainer. Each non-empty line is one example:

```json
{"messages":[{"role":"system","content":"Answer only from the supplied numbered context. Cite factual claims as [n]. If the context is insufficient, reply exactly INSUFFICIENT_CONTEXT."},{"role":"user","content":"CONTEXT:\n[1] ...retrieved source text...\n\nQUESTION: ..."},{"role":"assistant","content":"...grounded answer... [1]"}]}
```

Keep the actual retrieved passages in the user message. Do not train the model to
memorize well records or regulatory facts without context: those belong in PostgreSQL
and RAG. Include the production system instruction and realistic numbered contexts when
creating final examples. Assistant answers should use only those contexts.

`drafts.jsonl` is a review queue, **not** training data. It records high-value scenarios
from observed failures without inventing source passages or target answers. Resolve each
draft against the database/documents, write the final grounded answer, then move the
approved example into `train.jsonl` or `eval.jsonl`.

## Initial workflow

1. Review and resolve the scenarios in `drafts.jsonl`.
2. Create approved conversational examples in `train.jsonl`; reserve distinct questions
   and source passages in `eval.jsonl` (never copy the same example into both).
3. Validate before any training:

   ```powershell
   rtk proxy python ml/finetune/validate_dataset.py --allow-empty
   ```

   `--allow-empty` is useful while the scaffold has no approved samples. Remove it once
   the dataset is ready; validation then requires both splits to contain examples.
4. Keep the evaluation split untouched while iterating on training examples. Measure
   grounded correctness, citation correctness, and appropriate abstention before
   considering deployment.

Suggested initial coverage:

- directly answerable fact from retrieved text, with a citation;
- SQL returns no rows, but retrieved documents answer the question;
- SQL returns no rows and retrieved passages do not answer it (abstain);
- misspelled well name, with a grounded correction/clarification rather than a guessed
  fact;
- relevant-looking context that does not actually answer the question (abstain).

The first-pass dataset should be small and carefully reviewed (for example, 30–50
examples split by scenario, with a separate held-out evaluation set). Add paraphrases
only when they reflect real user phrasing; avoid near-duplicate leakage between splits.
