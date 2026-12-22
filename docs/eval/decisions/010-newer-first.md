# 010 — Of two notes that fit about equally, the newer one first (promoted, 0.1)

**Why.** The owner's rule: where two sources disagree, the newer one counts if
it can be trusted. The date decided only an exact tie of scores, so an older
note a few words shorter came before the one that replaced it. This is a nudge
between near-equals: a note that says the words twice still wins. What settles a
disagreement is the reader, who is shown the dates and told the rule.

**Change.** Among the notes that match, the newest gains a tenth of its score
(`_NEWER_BOOST = 0.1`), and the gain halves with every 90 days a note is older
(`_NEWER_HALVES`). Undated notes, notes dated in the future, and notes with a
warning label (`social`, `derived`, `injection` and the like) gain nothing. Only
the 50 best matches are looked at: the labels are read from the whole text, and
doing that for every match made a search over 4,000 notes 18 times slower.

| boost   | dev MRR                 | held-out MRR            | Recall@5         |
| ------- | ----------------------- | ----------------------- | ---------------- |
| 0.05    | +0.003 [+0.000, +0.008] | -0.000 [-0.001, +0.000] | unchanged (both) |
| **0.1** | +0.010 [-0.001, +0.032] | -0.000 [-0.001, +0.000] | unchanged (both) |
| 0.2     | +0.010 [-0.001, +0.032] | -0.008 [-0.025, +0.000] | unchanged (both) |

All three are non-inferior; none is a proven gain on this set, which has no
cases of two undeclared, disagreeing notes. 0.1 is kept for the rule it carries
out (`tests/test_newer.py`), not for the numbers. 0.2 begins to cost held-out
rank and gives nothing more.
