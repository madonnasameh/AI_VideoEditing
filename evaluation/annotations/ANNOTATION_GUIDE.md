# Annotation Guide – AI Video Editing Project

## 1. Purpose

This guide defines the annotation process for educational lecture videos used in the AI Video Editing project.

The goal is to create structured annotations that help the system understand educational content, identify important information, and generate shorter educational videos while preserving the original learning objectives.

## 2. Annotation Categories

Each lecture must be annotated using the following categories.

### 2.1 Teaching-Unit Boundaries
Identify the beginning and ending timestamps of each educational unit.

Example:
- Start: 02:10
- End: 03:20
- Topic: Linear Regression

Each teaching unit should cover one coherent concept.

### 2.2 Important Concepts
Identify the main concepts, definitions, theories, and formulas explained in the lecture.

Example:
- Linear Regression
- Mean Squared Error
- Loss Function

### 2.3 Must-Keep Segments
Identify segments containing essential educational information.

Examples:
- Important definitions.
- Mathematical formulas.
- Fundamental explanations.
- Important worked examples.

These segments should be preserved in the summarized video.

### 2.4 Removable Segments
Identify content that can be removed or shortened without affecting educational understanding.

Examples:
- Repeated explanations.
- Unnecessary pauses.
- Irrelevant discussions.
- Long introductions unrelated to the learning objectives.

### 2.5 Prerequisites
Identify concepts that students should understand before learning a particular topic.

Example:
- Understanding residuals before Mean Squared Error.
- Understanding linear combinations before column space.

### 2.6 Worked Examples
Identify practical examples, calculations, demonstrations, and problem-solving sections.

Record their timestamps and descriptions.

### 2.7 Slide Intervals
Identify when important slides, equations, diagrams, or visual explanations appear on screen.

Record:
- Slide start timestamp.
- Slide end timestamp.
- Description of displayed content.

## 3. Editing Labels

Every annotated segment must receive one editing label.

| Label | Description |
|---|---|
| KEEP | Essential educational content that must be preserved. |
| SHORTEN | Useful content that can be condensed. |
| REMOVE | Unnecessary content that can be deleted. |
| HIGHLIGHT | Particularly important concepts or explanations that deserve emphasis. |

## 4. Importance Levels

Assign an importance score between 0 and 1.

| Score | Importance |
|---|---|
| 0.9–1.0 | Critical |
| 0.7–0.89 | High |
| 0.4–0.69 | Medium |
| 0.0–0.39 | Low |

Importance should be based on educational value, not video duration.

## 5. Annotation Rules

1. All timestamps must be recorded in seconds.
2. Start timestamps must be smaller than end timestamps.
3. Teaching units must follow the original lecture order.
4. Important definitions and formulas must not be removed.
5. Worked examples should be preserved whenever they contribute to understanding.
6. Repeated explanations can be shortened rather than automatically removed.
7. Prerequisites must reflect actual learning dependencies.
8. Slide intervals should correspond to actual visual content.
9. All annotations must follow the structure defined in `annotation.schema.json`.
10. Annotations must be checked against the original video before being considered complete.

## 6. Annotation Output

Each lecture must have its own JSON annotation file.

Example:

`lecture_001.json`

The JSON file must contain:
- Video metadata.
- Teaching-unit boundaries.
- Important concepts.
- Editing labels.
- Importance scores.
- Prerequisites.
- Worked examples.
- Slide intervals.

## 7. Quality Control

Before approving an annotation:

- Verify all timestamps against the original video.
- Check that all important concepts are included.
- Ensure removable segments do not contain essential information.
- Verify that prerequisites are logically correct.
- Validate the JSON file against `annotation.schema.json`.

## 8. Final Objective

The annotations will serve as reference data for developing and evaluating the AI Video Editing system.

The system should use these annotations to identify important educational segments, remove unnecessary content, and produce shorter videos that preserve the original lecture's educational value.
## Timestamp Convention

All timestamps MUST be represented in milliseconds (ms).

- 1 second = 1000 milliseconds.
- Start timestamps must be smaller than end timestamps.
- All annotation timestamps must use integer values.
- Do not mix seconds and milliseconds.

Example:
02:10 = 130000 ms
03:20 = 200000 ms