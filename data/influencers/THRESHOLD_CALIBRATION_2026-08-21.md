# Threshold Calibration: Saved X Candidate Outputs

> **Historical calculation:** `normalized-simple-lexical-v3`. The original
> JSON outputs are preserved unchanged; this report records the earlier
> calibration model and is not a recalculation of the current runtime.

## Scope and method

This calibration evaluates 50 saved candidate records from five files using the
agreed independent relevance design:

```text
hybrid relevance = 0.60 × lexical overlap + 0.40 × normalized MiniLM similarity
```

This historical report first normalized text (case, punctuation, hyphens,
hashtags, camel-case hashtags, whitespace, and basic plural forms). A full
normalized phrase match was worth `1.0`; a match on one word of a multi-word
term was worth `0.5`. All terms had equal weight. The lexical score was
`0.50 × bio score + 0.50 × average post score`. Semantic similarity compares
the supplied company summary with candidate bio plus up to five saved recent
posts.

The current runtime uses soft-saturating word weights and a fixed five-point
evidence budget per bio/post surface; see the relevance design in
`X_DISCOVERY_PERSISTENT_QUEUE_PLAN.md`.

Final-score weights remain undecided, so this report intentionally does not
show a recalculated final score or rerank candidates.

Judgement labels were made from the saved X URL, bio, and recent-post content:

- **Related**: likely valuable topic influencer for the supplied company.
- **Borderline**: related field, but weak fit, wrong geography/audience, or not
clearly an influencer for this company.
- **Unrelated**: no credible fit.

## Historical results: fixed denominator of 5

Each bio/post surface divides its matched evidence by `5`, regardless of the
number of configured related terms, and caps that surface score at `1.0`.

| Company | Handle | Lexical | Semantic | Hybrid |
| --- | --- | ---: | ---: | ---: |
| Marketing Eye | @codyplof | 0.330 | 0.237 | 0.293 |
| Marketing Eye | @ggreenwald | 0.300 | 0.098 | 0.219 |
| Marketing Eye | @garrytan | 0.300 | 0.131 | 0.232 |
| Marketing Eye | @AlexMonahaqyrt | 0.300 | 0.148 | 0.239 |
| Marketing Eye | @ConnorGillivan | 0.190 | 0.357 | 0.257 |
| Marketing Eye | @dmscott | 0.490 | 0.427 | 0.465 |
| Marketing Eye | @briansolis | 0.060 | 0.007 | 0.039 |
| Marketing Eye | @crestodina | 0.050 | 0.273 | 0.139 |
| Marketing Eye | @bhalligan | 0.010 | 0.000 | 0.006 |
| Marketing Eye | @BrennerMichael | 0.000 | 0.044 | 0.018 |
| Robotic Marketer | @randfish | 0.700 | 0.443 | 0.597 |
| Robotic Marketer | @cspenn | 0.400 | 0.526 | 0.451 |
| Robotic Marketer | @jonmiller | 0.450 | 0.498 | 0.469 |
| Robotic Marketer | @chiefmartec | 0.200 | 0.504 | 0.322 |
| Robotic Marketer | @dmscott | 0.350 | 0.166 | 0.277 |
| Robotic Marketer | @PamMktgNut | 0.200 | 0.294 | 0.238 |
| Robotic Marketer | @DemandDarrell | 0.350 | 0.257 | 0.313 |
| Robotic Marketer | @markwschaefer | 0.350 | 0.130 | 0.262 |
| Robotic Marketer | @briansolis | 0.050 | 0.044 | 0.047 |
| Robotic Marketer | @neilpatel | 0.000 | 0.085 | 0.034 |
| AgForce | @SecRollins | 0.130 | 0.112 | 0.123 |
| AgForce | @SenTedCruz | 0.020 | 0.000 | 0.012 |
| AgForce | @SantaCarotaBeef | 0.050 | 0.156 | 0.092 |
| AgForce | @VictoriaAtkins | 0.150 | 0.100 | 0.130 |
| AgForce | @HomerPavlos | 0.000 | 0.000 | 0.000 |
| AgForce | @RennickGBR | 0.010 | 0.015 | 0.012 |
| AgForce | @SamaHoole | 0.020 | 0.075 | 0.042 |
| AgForce | @GasBuddyGuy | 0.010 | 0.000 | 0.006 |
| AgForce | @TheAliceSmith | 0.020 | 0.000 | 0.012 |
| AgForce | @tosincamusan | 0.050 | 0.000 | 0.030 |
| Axecom telecom | @robert_ivanhoe | 0.100 | 0.273 | 0.169 |
| Axecom telecom | @MattWalshBlog | 0.050 | 0.000 | 0.030 |
| Axecom telecom | @RoshanKrRaii | 0.050 | 0.148 | 0.089 |
| Axecom telecom | @billylahiff | 0.200 | 0.000 | 0.120 |
| Axecom telecom | @BrianJBerletic | 0.000 | 0.000 | 0.000 |
| Axecom telecom | @disruptivedean | 0.050 | 0.186 | 0.105 |
| Axecom telecom | @khrachvik | 0.050 | 0.000 | 0.030 |
| Axecom telecom | @robinsonmeyer | 0.050 | 0.020 | 0.038 |
| Axecom telecom | @rtehrani | 0.020 | 0.000 | 0.012 |
| Axecom telecom | @aschmitt | 0.030 | 0.000 | 0.018 |
| Axecom | @RogerEntner | 0.150 | 0.407 | 0.253 |
| Axecom | @disruptivedean | 0.025 | 0.277 | 0.126 |
| Axecom | @mikeddano | 0.025 | 0.143 | 0.072 |
| Axecom | @WillTownTech | 0.050 | 0.224 | 0.120 |
| Axecom | @benwood | 0.025 | 0.081 | 0.047 |
| Axecom | @paolopescatore | 0.025 | 0.051 | 0.035 |
| Axecom | @saschasegan | 0.025 | 0.000 | 0.015 |
| Axecom | @caro_milanesi | 0.000 | 0.000 | 0.000 |
| Axecom | @richardawebb | 0.050 | 0.091 | 0.066 |
| Axecom | @tanaysinght | 0.000 | 0.000 | 0.000 |

## Historical v2 tables and judgements



## Marketing Eye


| Handle | Lexical score | Semantic score | Hybrid relevance | Judgement |
| --- | ---: | ---: | ---: | --- |
| @ConnorGillivan | 0.095 | 0.357 | 0.200 | Related |
| @codyplof | 0.165 | 0.237 | 0.194 | Related |
| @ggreenwald | 0.150 | 0.098 | 0.129 | Unrelated |
| @garrytan | 0.150 | 0.131 | 0.142 | Borderline |
| @AlexMonahaqyrt | 0.150 | 0.148 | 0.149 | Borderline |
| @briansolis | 0.030 | 0.007 | 0.021 | Borderline |
| @bhalligan | 0.005 | 0.000 | 0.003 | Related |
| @crestodina | 0.025 | 0.273 | 0.124 | Related |
| @dmscott | 0.245 | 0.427 | 0.318 | Related |
| @BrennerMichael | 0.000 | 0.044 | 0.018 | Related |




## Robotic Marketer


| Handle | Lexical score | Semantic score | Hybrid relevance | Judgement |
| --- | ---: | ---: | ---: | --- |
| @chiefmartec | 0.100 | 0.504 | 0.262 | Related |
| @randfish | 0.350 | 0.443 | 0.387 | Related |
| @cspenn | 0.200 | 0.526 | 0.331 | Related |
| @PamMktgNut | 0.100 | 0.294 | 0.178 | Related |
| @jonmiller | 0.225 | 0.498 | 0.334 | Related |
| @neilpatel | 0.000 | 0.085 | 0.034 | Related |
| @briansolis | 0.025 | 0.044 | 0.032 | Borderline |
| @dmscott | 0.175 | 0.166 | 0.172 | Related |
| @DemandDarrell | 0.175 | 0.257 | 0.208 | Related |
| @markwschaefer | 0.175 | 0.130 | 0.157 | Related |




## AgForce


| Handle | Lexical score | Semantic score | Hybrid relevance | Judgement |
| --- | ---: | ---: | ---: | --- |
| @SenTedCruz | 0.010 | 0.000 | 0.006 | Borderline |
| @HomerPavlos | 0.000 | 0.000 | 0.000 | Unrelated |
| @SecRollins | 0.065 | 0.112 | 0.084 | Borderline |
| @RennickGBR | 0.005 | 0.015 | 0.009 | Borderline |
| @SamaHoole | 0.010 | 0.075 | 0.036 | Unrelated |
| @SantaCarotaBeef | 0.025 | 0.156 | 0.077 | Borderline |
| @GasBuddyGuy | 0.005 | 0.000 | 0.003 | Unrelated |
| @TheAliceSmith | 0.010 | 0.000 | 0.006 | Unrelated |
| @VictoriaAtkins | 0.075 | 0.100 | 0.085 | Borderline |
| @tosincamusan | 0.025 | 0.000 | 0.015 | Unrelated |


No saved AgForce candidate is a clear **Related** result for the specific
Queensland agricultural-advocacy audience. The closest candidates are policy
or producer-adjacent accounts outside the target geography.

## Axecom — Telecommunications discovery file


| Handle | Lexical score | Semantic score | Hybrid relevance | Judgement |
| --- | ---: | ---: | ---: | --- |
| @MattWalshBlog | 0.025 | 0.000 | 0.015 | Unrelated |
| @robert_ivanhoe | 0.050 | 0.273 | 0.139 | Unrelated |
| @RoshanKrRaii | 0.025 | 0.148 | 0.074 | Unrelated |
| @BrianJBerletic | 0.000 | 0.000 | 0.000 | Unrelated |
| @disruptivedean | 0.025 | 0.186 | 0.090 | Related |
| @khrachvik | 0.025 | 0.000 | 0.015 | Unrelated |
| @robinsonmeyer | 0.025 | 0.020 | 0.023 | Borderline |
| @billylahiff | 0.100 | 0.000 | 0.060 | Unrelated |
| @rtehrani | 0.010 | 0.000 | 0.006 | Borderline |
| @aschmitt | 0.015 | 0.000 | 0.009 | Unrelated |




## Axecom — Axecom discovery file


| Handle | Lexical score | Semantic score | Hybrid relevance | Judgement |
| --- | ---: | ---: | ---: | --- |
| @disruptivedean | 0.013 | 0.277 | 0.118 | Related |
| @mikeddano | 0.013 | 0.143 | 0.065 | Related |
| @RogerEntner | 0.075 | 0.407 | 0.208 | Related |
| @benwood | 0.013 | 0.081 | 0.040 | Related |
| @WillTownTech | 0.025 | 0.224 | 0.105 | Related |
| @caro_milanesi | 0.000 | 0.000 | 0.000 | Borderline |
| @paolopescatore | 0.013 | 0.051 | 0.028 | Related |
| @saschasegan | 0.013 | 0.000 | 0.008 | Borderline |
| @richardawebb | 0.025 | 0.091 | 0.051 | Related |
| @tanaysinght | 0.000 | 0.000 | 0.000 | Related |




## Calibration conclusion

Do **not** set a production `minimum_relevance_score` from this calibration
alone. Relaxed one-word matching improves recall, but it does not cleanly
separate the judged classes:

- Marketing Eye's unrelated `@ggreenwald` receives lexical `0.159` and hybrid
`0.135`, because a generic marketing mention is enough for partial credit.
- AgForce's unrelated `@SamaHoole` receives hybrid `0.072`, while several
plausible policy/producer accounts are in the same range.
- Axecom's unrelated `@robert_ivanhoe` receives hybrid `0.139`, above its
  related telecom specialist `@disruptivedean` in one saved output (`0.090`).

This is the intended recall/precision trade-off of the simple rule: a single
word from a two-word phrase is useful evidence, not proof of fit. Vocabulary
coverage still matters; for example, `Telecommunications` does not match
`telecom` until it is added as an explicit term or alias.

### Required next calibration step

Expand the explicit related-term lists with curated, safe variants and rerun
this same judge set. This remains deterministic and does not require an LLM or
additional NLP model. Suggested additions to review:


| Company          | Candidate term variants to consider                                                                      |
| ---------------- | -------------------------------------------------------------------------------------------------------- |
| Marketing Eye    | `marketing`, `B2B`, `SaaS marketing`, `demand generation`, `marketing operations`                        |
| Robotic Marketer | `AI`, `automation`, `marketing operations`, `demand generation`, `content strategy`                      |
| AgForce          | `agriculture`, `agricultural`, `farming`, `farmers`, `livestock`, `beef`, `rural policy`, `water access` |
| Axecom           | `telecom`, `broadband`, `mobile networks`, `5G`, `wireless`, `network`, `internet connectivity`          |


After reviewing any desired explicit term additions, rerun this same judge set
and select a relevance minimum from the resulting recall/precision trade-off.
The final-score threshold still needs a real queue run because its `frequently appeared` component is unavailable in historical JSON.
