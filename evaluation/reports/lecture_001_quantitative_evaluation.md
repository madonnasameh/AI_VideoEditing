# Quantitative Evaluation – Lecture 001
## AI Annotation Against a Human Reference

### 1. Purpose and source files
This report compares the AI-generated annotation (`lecture_001_ai_second_annotator.json`) against the human reference (`lecture_001.json`) for the same 3,134,369 ms educational lecture.

### 2. Matching procedure
For each time-bounded category, intervals were compared using temporal Intersection over Union (IoU):

**IoU = duration of interval intersection / duration of interval union**

A one-to-one maximum-IoU assignment was created between human-reference items and AI items. A matched pair was counted as a true positive when its IoU met the selected threshold. Results are reported at two thresholds:
- **IoU ≥ 0.30:** permissive temporal-overlap criterion.
- **IoU ≥ 0.50:** stricter temporal-overlap criterion.

Precision = matched AI items / all AI items.  
Recall = matched human-reference items / all human-reference items.  
F1 = harmonic mean of precision and recall.

### 3. Quantitative results

| Category | IoU threshold | Matches (TP) | AI items | Human items | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Teaching Units | 0.30 | 11 | 15 | 16 | 0.733 | 0.688 | 0.710 |
| Teaching Units | 0.50 | 6 | 15 | 16 | 0.400 | 0.375 | 0.387 |
| Important Concepts | 0.30 | 9 | 12 | 14 | 0.750 | 0.643 | 0.692 |
| Important Concepts | 0.50 | 4 | 12 | 14 | 0.333 | 0.286 | 0.308 |
| Must-Keep Segments | 0.30 | 4 | 6 | 7 | 0.667 | 0.571 | 0.615 |
| Must-Keep Segments | 0.50 | 3 | 6 | 7 | 0.500 | 0.429 | 0.462 |
| Removable Segments | 0.30 | 3 | 4 | 7 | 0.750 | 0.429 | 0.545 |
| Removable Segments | 0.50 | 2 | 4 | 7 | 0.500 | 0.286 | 0.364 |
| Worked Examples | 0.30 | 4 | 6 | 6 | 0.667 | 0.667 | 0.667 |
| Worked Examples | 0.50 | 3 | 6 | 6 | 0.500 | 0.500 | 0.500 |
| Slide Intervals | 0.30 | 4 | 6 | 19 | 0.667 | 0.211 | 0.320 |
| Slide Intervals | 0.50 | 4 | 6 | 19 | 0.667 | 0.211 | 0.320 |

### 4. Categories not scored with temporal IoU

**Prerequisites** are not time-bounded intervals, so temporal IoU is not applicable. Both annotations contain 8 prerequisite entries. Their wording and grouping differ; a separate semantic rubric or manually reviewed mapping is required before calculating precision, recall, or F1 for this category.

### 5. Interpretation

- The permissive threshold (IoU ≥ 0.30) produces higher overlap scores than the stricter threshold, as expected.
- Teaching-unit and concept scores are sensitive to segmentation granularity: one annotator may combine two topics while the other separates them.
- Slide-interval recall is low because the AI annotation contains only 6 sampled intervals while the human reference contains 19 intervals. This reflects sparse AI interval coverage under the current files; it is not, by itself, proof that the visual descriptions are incorrect.
- The metrics above measure **temporal overlap only**. They do not establish that paired items have equivalent meanings, that their labels are correct, or that an editing decision is educationally appropriate.
- Consequently, these are provisional temporal-matching metrics, not final semantic annotation accuracy scores.

### 6. Important limitations

1. The human annotation is treated as the reference, not as an infallible ground truth.
2. Maximum-IoU matching is performed independently within each category and does not enforce semantic equivalence.
3. The AI annotation is marked `preliminary_unverified`; its sampled visual evidence does not provide exhaustive frame-level verification.
4. The scores should not be described as human-to-human inter-annotator agreement. This is an AI-versus-human-reference evaluation.
5. The metrics should be accompanied by manual review of matched and unmatched items before drawing strong conclusions.

### 7. Recommended next step

Add a second-stage semantic review: inspect each proposed temporal match, label it as semantically equivalent or not equivalent, and document split/merge cases. Only after that review should final semantic precision, recall, and F1 be reported.

---
**Evaluation status:** Preliminary quantitative temporal evaluation  
**Video ID:** lecture_001  
**Duration:** 3,134,369 ms
