# Metric definitions (src/ai_media_buyer/analytics/metrics.py)

| Metric | Formula | Zero denominator |
|---|---|---|
| CPA / CPL / cost per result | spend / results | undefined (None) |
| ROAS | conversion value / spend | undefined |
| CTR | clicks / impressions × 100 | undefined |
| CPC | spend / clicks | undefined |
| CPM | spend / impressions × 1000 | undefined |

Blended values always use summed numerators and denominators. Zero results ≠ missing data:
missing or negative values mark the ad's data invalid, and invalid data never justifies a pause.
Awareness campaigns use thousand-impressions as the result unit (cost per result = CPM).
Partial first days after an edit/learning reset are excluded from evaluation windows.
Attributed revenue is not net profit.
