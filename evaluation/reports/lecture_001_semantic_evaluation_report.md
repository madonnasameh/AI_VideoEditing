# Semantic Evaluation Report --- Lecture 001

## 1. Purpose and evaluation setup

This report compares the human reference annotation (`lecture_001.json`)
with the AI second-annotator output
(`lecture_001_ai_second_annotator.json`) for the same 3,134,369 ms
educational lecture.

The human reference is marked `verified`; the AI annotation is marked
`preliminary_unverified`. The comparison is an adjudicated semantic
comparison of annotation content. It is separate from the temporal-IoU
evaluation reported elsewhere.

**Matching policy** - **Strong**: the AI item expresses the same
substantive idea or editing intent as the human item. - **Partial**:
related content is present, but an important part is missing,
broader/narrower, or not sufficiently specific. - **Missing**: no
suitable AI counterpart was identified. - Strict metrics count only
Strong matches as true positives (TP). Partial matches are not counted
as TP; they remain an unmatched human item (FN) and an unmatched AI item
(FP). This conservative rule avoids inflating performance. - Matching is
one-to-one within each category. An AI item is not reused to satisfy
multiple human items. This matters when one AI concept combines the row
and column interpretations of matrix-vector multiplication.

## 2. Category-level results

  ----------------------------------------------------------------------------------
  Category             Human   AI items     Strong   Precision     Recall         F1
                       items               matches                        
                                              (TP)                        
  --------------- ---------- ---------- ---------- ----------- ---------- ----------
  Important               14         12          9       0.750      0.643      0.692
  concepts                                                                

  Must-keep                7          6          5       0.833      0.714      0.769
  segments                                                                

  Removable                7          4          3       0.750      0.429      0.545
  segments                                                                

  Prerequisites            8          8          6       0.750      0.750      0.750

  Worked examples          6          6          5       0.833      0.833      0.833
  ----------------------------------------------------------------------------------

Formulae: Precision = TP / AI items; Recall = TP / Human items; F1 = 2 ×
Precision × Recall / (Precision + Recall).

These are strict semantic scores based on the adjudications below. They
are not temporal-IoU scores and should not be combined with the temporal
metrics into one score.

## 3. Adjudicated matching details

### 3.1 Important concepts

  -----------------------------------------------------------------------
  Human reference concept AI counterpart          Adjudication
  ----------------------- ----------------------- -----------------------
  Row-Based Matrix-Vector Matrix-vector           Strong
  Multiplication          multiplication          

  Column-Based            Matrix-vector           Partial
  Matrix-Vector           multiplication          
  Multiplication                                  

  Column Space            Column space            Strong

  Rank and Linear         Linear independence /   Strong
  Independence            subspace dimension and  
                          geometry                

  Basis for the Column    Basis for the column    Strong
  Space                   space                   

  A = CR Factorization    A = CR factorization    Strong

  Equality of Row Rank    Row rank equals column  Strong
  and Column Rank         rank                    

  Row Space and Transpose Row space as column     Strong
                          space of transpose      

  Random Sampling Through Rank-one structure and  Partial
  Ax                      sampling                

  Column Space Under      No direct counterpart   Missing
  Matrix Products (ABCx)                          

  CUR Factorization       Low-rank structure and  Partial
                          sampling / CUR preview  

  Outer Products          Outer product and sum   Strong
                          of outer products       

  Computational           Matrix multiplication   Strong
  Complexity              operation count         

  Row-by-Column Matrix    No distinct counterpart Missing
  Multiplication                                  
  -----------------------------------------------------------------------

The single AI matrix-vector multiplication concept combines two human
concepts. Under one-to-one matching, it cannot count as a full match for
both.

### 3.2 Must-keep segments

  -----------------------------------------------------------------------
  Human reference segment AI counterpart          Adjudication
  ----------------------- ----------------------- -----------------------
  Column-based            Column space            Partial
  multiplication and                              
  column space                                    

  Rank, independent       Independent columns and Strong
  columns, and basis      basis                   

  A = CR, row space, and  A = CR plus row space   Strong
  rank equality           and rank equality       

  Random sampling through Sampling the column     Strong
  Ax                      space with Ax           

  CUR factorization       No direct counterpart   Missing

  Outer-product           Outer product and sum   Strong
  interpretation          of outer products       

  MNP multiplication      MNP operation count     Strong
  count                                           
  -----------------------------------------------------------------------

### 3.3 Removable segments

  -----------------------------------------------------------------------
  Human reference segment AI counterpart          Adjudication
  ----------------------- ----------------------- -----------------------
  Course introduction --- Opening --- shorten     Strong
  shorten                                         

  Random-sampling         No direct counterpart   Missing
  extended discussion ---                         
  shorten                                         

  ABCx question ---       No direct counterpart   Missing
  shorten                                         

  A = CR clarification    No direct counterpart   Missing
  --- shorten                                     

  Course logistics ---    Course logistics ---    Strong
  shorten                 shorten                 

  Detailed multiplication Hesitation before cost  Partial
  count --- shorten       calculation --- shorten 

  Lecture closing ---     Lecture closing ---     Strong
  remove                  shorten                 
  -----------------------------------------------------------------------

### 3.4 Prerequisites

  -----------------------------------------------------------------------
  Human prerequisite      AI counterpart          Adjudication
  ----------------------- ----------------------- -----------------------
  Vectors                 Vectors and matrices    Strong

  Matrices and Matrix     Vectors and matrices    Strong
  Dimensions                                      

  Dot Products            Dot product             Strong

  Linear Combinations     Linear combinations     Strong

  Linear Independence and Linear independence     Strong
  Dependence                                      

  Matrix Transpose        Transpose               Strong

  Independent Columns and Basis and dimension     Partial
  Column-Space Basis                              

  Matrix Multiplication   Dot product / matrix    Partial
                          dimensions              
  -----------------------------------------------------------------------

The AI adds "Span" as a prerequisite without a direct human counterpart.
The human matrix-multiplication prerequisite is broader than the AI's
dot-product and dimensions entries, so it is only a partial match.

### 3.5 Worked examples

  -----------------------------------------------------------------------
  Human worked example    AI counterpart          Adjudication
  ----------------------- ----------------------- -----------------------
  Rank and Independent    Choosing independent    Partial
  Columns                 columns                 

  Constructing a          Choosing independent    Strong
  Column-Space Basis      columns                 

  A = CR Factorization    Building R in A = CR    Strong

  Row-Space Basis and     Checking a basis for    Strong
  Rank Equality           the row space           

  Matrix Multiplication   Expressing AB through   Strong
  as Outer Products       outer products          

  Counting Matrix         Counting                Strong
  Multiplication          multiplications for AB  
  Operations                                      
  -----------------------------------------------------------------------

The AI includes an additional worked example on sampling the column
space with Ax that is not a distinct human worked-example entry. The
"choosing independent columns" example is assigned to the basis example
for strict one-to-one scoring; it is only a partial counterpart for the
human rank example.

## 4. Teaching-unit comparison

The human reference divides the lecture into 16 teaching units, while
the AI annotation uses 15. The AI generally captures the lecture's main
progression, but it merges some distinctions that the human reference
preserves: - The human separates row-view and column-view matrix-vector
multiplication; the AI combines them. - The human has separate units for
column space, rank, basis construction, A = CR, row-space/rank equality,
random sampling, ABCx, clarification of A = CR, and CUR. - The AI groups
some of these into broader blocks, including a combined
low-rank/sampling/CUR preview. - The final matrix-multiplication
material is split differently: the AI separates column-times-row
products from the sum of outer products, while the human includes these
in a broader columns-by-rows unit.

This is a meaningful granularity difference, not automatically evidence
that the AI missed all the underlying content. A formal teaching-unit
score would require a separately adjudicated one-to-one boundary/topic
matching table; no teaching-unit semantic F1 is asserted here.

## 5. Slide-interval and visual-evidence assessment

The human annotation contains 19 slide intervals marked verified. The AI
annotation contains 6 broader intervals, all marked `verified: false`.

The AI descriptions explicitly identify sampled review times and state
that intermediate transitions were not exhaustively checked. The samples
support broad visual descriptions of: - matrix-vector multiplication and
column space; - rank, independent columns, and A = CR; -
row-space/column-rank relationships; - random-vector sampling and
CUR-related notation; - the transition to matrix multiplication and the
outer-product formulation.

The AI's six broad intervals do not provide the same temporal
granularity as the 19 human intervals. In addition, the AI correctly
leaves its visual verification flags false. Those flags should not be
changed to true based only on sparse sampled frames.

No slide-interval semantic F1 is reported here. The previous
temporal-IoU report evaluates interval overlap separately.

## 6. Interpretation

-   **Worked examples (F1 0.833)** are the strongest category under the
    strict one-to-one semantic policy. The AI captures most of the
    worked-example structure, with the rank example only partially
    represented.
-   **Must-keep segments (F1 0.769)** show good coverage of the main
    mathematical content. The clearest omission is the distinct CUR
    segment; the column-space core is only partially matched.
-   **Prerequisites (F1 0.750)** show broad alignment, but the AI uses a
    different level of abstraction for basis/dimension and matrix
    multiplication.
-   **Important concepts (F1 0.692)** reveal omissions and granularity
    differences, particularly ABCx and the distinct row-by-column
    multiplication concept, plus the merged row/column matrix-vector
    concept.
-   **Removable segments (F1 0.545)** are the weakest category. The AI
    misses several human-identified condensation opportunities: the
    extended random-sampling discussion, ABCx question, and A = CR
    clarification. It does identify the opening, logistics, and closing.

## 7. Limitations

1.  Semantic matching is based on the supplied annotation descriptions
    and the documented adjudication, not an independent domain-expert
    panel.
2.  Strict scoring treats partial matches as both an unmatched human
    item and an unmatched AI item. This is intentionally conservative.
3.  The one-to-one policy prevents a merged AI item from being counted
    as a full match for multiple human items.
4.  Prerequisites are not time-aligned segments; they are compared by
    topic meaning.
5.  The AI visual intervals are based on sparse sampled frames and
    remain preliminary/unverified.
6.  The results apply to this one lecture and should not be generalized
    to all lecture types or videos.

## 8. Recommended improvements to the AI annotator

1.  Preserve distinct concepts when the lecture explicitly teaches
    separate interpretations, especially row-view versus column-view
    matrix-vector multiplication.
2.  Detect short but conceptually distinct sections such as ABCx and CUR
    instead of absorbing them into neighboring broad topics.
3.  Produce more precise removable-segment suggestions, including
    extended explanations and clarifications that can be condensed
    without deleting the core argument.
4.  Separate rank identification from basis construction when both are
    taught as distinct worked-example objectives.
5.  Generate slide intervals at finer granularity and keep
    `verified: false` until visual transitions have been checked across
    the full interval.
6.  Retain evidence timestamps and make clear whether a claim is
    supported by transcript, sampled frames, or exhaustive visual
    review.

## 9. Conclusion

For Lecture 001, the AI second annotator demonstrates useful semantic
coverage, especially for worked examples and must-keep mathematical
content. Its main weaknesses are omissions of distinct concepts and
editing opportunities, over-merging of related topics, and lower
visual-interval granularity. The strict semantic F1 scores range from
0.545 for removable segments to 0.833 for worked examples. These results
support using the AI output as a strong preliminary annotation that
still requires human verification, rather than as a verified replacement
for the human reference.
