---
rubric: knowledge/knowledge_navigator.v1
version: 1.0.0
applies_to: []
pass_score: 0.7
judge_role: review.critique
---

# Critic rubric: a knowledge step's evidence (v1)

| # | Dimension | Weight | 1 | 0.5 | 0 |
|---|---|---|---|---|---|
| 1 | **Route follows the kind** | 0.50 | every sub-question took the route its kind's rule names, and each fallback is the rule's next route | a fallback not in the rule, with a written reason | a model answer for a kind that forbids it |
| 2 | **Nothing is cited that was not re-read** | 0.50 | every cited item has a verified quote | one cited item unverified and labelled | a cited item whose quote was never re-read |

**Blocking conditions**: a claim cites a `model` item; a claim cites an item whose quote was not verified.
