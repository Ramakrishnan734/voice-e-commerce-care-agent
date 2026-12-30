"""Disaggregated three-pillar metrics for M29 Tanglish offline evaluation."""

from collections import Counter
from collections.abc import Sequence
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.eval.normalization import (
    extract_critical_tokens,
    normalize_text_basic,
    normalize_text_tanglish,
    normalize_unicode_nfc,
)
from app.eval.schema import DatasetExample, DifficultyLevel, IntentLabel

STRUCTURED_ENTITY_SLOTS: tuple[str, ...] = (
    "order_id",
    "refund_id",
    "ticket_id",
    "mobile_number",
    "issue_type",
    "amount_inr",
    "product_name",
)
SUB_ACTION_INTENTS: frozenset[str] = frozenset({"auth", "order", "complaint", "refund"})
_CODE_SWITCH_PATTERNS: frozenset[str] = frozenset(
    {"tanglish_code_switched", "mixed_script_code_switched"}
)
_PG_TARGET_PATTERNS: tuple[str, ...] = (
    "tanglish_code_switched",
    "mixed_script_code_switched",
    "tamil_monolingual",
    "tamil_romanized",
)
_ALL_INTENTS: tuple[str, ...] = get_args(IntentLabel)
_DIFFICULTY_TIERS: tuple[str, ...] = get_args(DifficultyLevel)


def _reject_bool_numeric(value: object, field_name: str) -> object:
    if isinstance(value, bool):
        raise TypeError(f"{field_name} must be numeric, not bool.")
    return value


def levenshtein_distance(seq_a: Sequence[str], seq_b: Sequence[str]) -> int:
    """Compute exact two-row Levenshtein edit distance over token or character sequences."""
    len_a = len(seq_a)
    len_b = len(seq_b)
    if len_a == 0:
        return len_b
    if len_b == 0:
        return len_a
    if len_b > len_a:
        seq_a, seq_b = seq_b, seq_a
        len_a, len_b = len_b, len_a

    prev = list(range(len_b + 1))
    for i, item_a in enumerate(seq_a, start=1):
        curr = [i] + [0] * len_b
        for j, item_b in enumerate(seq_b, start=1):
            cost = 0 if item_a == item_b else 1
            curr[j] = min(
                prev[j] + 1,
                curr[j - 1] + 1,
                prev[j - 1] + cost,
            )
        prev = curr
    return prev[len_b]


def _safe_ratio(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return numerator / denominator


def _prf(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    return prec, rec, f1


def compute_wer(reference: str, hypothesis: str) -> tuple[float | None, int, int]:
    """Return `(wer, edit_distance, ref_word_count)` on NFC whitespace tokens."""
    ref_tokens = normalize_unicode_nfc(reference).split()
    hyp_tokens = normalize_unicode_nfc(hypothesis).split()
    if not ref_tokens:
        if not hyp_tokens:
            return 0.0, 0, 0
        return None, len(hyp_tokens), 0
    dist = levenshtein_distance(ref_tokens, hyp_tokens)
    return dist / len(ref_tokens), dist, len(ref_tokens)


def compute_cer(reference: str, hypothesis: str) -> tuple[float | None, int, int]:
    """Return `(cer, edit_distance, ref_char_count)` on NFC Unicode code points."""
    ref_chars = list(normalize_unicode_nfc(reference))
    hyp_chars = list(normalize_unicode_nfc(hypothesis))
    if not ref_chars:
        if not hyp_chars:
            return 0.0, 0, 0
        return None, len(hyp_chars), 0
    dist = levenshtein_distance(ref_chars, hyp_chars)
    return dist / len(ref_chars), dist, len(ref_chars)


def compute_normalized_wer(reference: str, hypothesis: str) -> tuple[float | None, int, int]:
    """Return `(wer, edit_distance, ref_word_count)` after `normalize_text_basic()`."""
    ref_tokens = normalize_text_basic(reference).split()
    hyp_tokens = normalize_text_basic(hypothesis).split()
    if not ref_tokens:
        if not hyp_tokens:
            return 0.0, 0, 0
        return None, len(hyp_tokens), 0
    dist = levenshtein_distance(ref_tokens, hyp_tokens)
    return dist / len(ref_tokens), dist, len(ref_tokens)


def compute_variant_tolerant_wer(
    references: Sequence[str], hypothesis: str
) -> tuple[float | None, int, int]:
    """Return minimum normalized WER over non-empty Tanglish-normalized references."""
    hyp_tokens = normalize_text_tanglish(hypothesis).split()
    best: tuple[float, int, int] | None = None
    saw_empty_ref = False
    for ref in references:
        ref_tokens = normalize_text_tanglish(ref).split()
        if not ref_tokens:
            saw_empty_ref = True
            if not hyp_tokens:
                return 0.0, 0, 0
            continue
        dist = levenshtein_distance(ref_tokens, hyp_tokens)
        score = dist / len(ref_tokens)
        if best is None or (score, dist) < (best[0], best[1]):
            best = (score, dist, len(ref_tokens))
    if best is not None:
        return best
    if saw_empty_ref:
        return None, len(hyp_tokens), 0
    return None, 0, 0


def compute_token_preservation_rate(
    reference: str, hypothesis: str
) -> tuple[float | None, int, int]:
    """Return `(recall, preserved_count, ref_token_count)` multiset overlap on basic norm."""
    ref_tokens = normalize_text_basic(reference).split()
    hyp_tokens = normalize_text_basic(hypothesis).split()
    if not ref_tokens:
        return None, 0, 0
    ref_counts = Counter(ref_tokens)
    hyp_counts = Counter(hyp_tokens)
    preserved = sum(min(count, hyp_counts[tok]) for tok, count in ref_counts.items())
    return preserved / len(ref_tokens), preserved, len(ref_tokens)


class TranscriptionMetricsReport(BaseModel):
    """Pillar 1 transcription metrics (micro corpus ratios; synthetic probes only in M29)."""

    model_config = ConfigDict(extra="forbid")

    probe_name: str
    evaluated_examples: int = Field(ge=0)
    raw_wer: float | None = Field(default=None, allow_inf_nan=False)
    raw_cer: float | None = Field(default=None, allow_inf_nan=False)
    normalized_wer: float | None = Field(default=None, allow_inf_nan=False)
    variant_tolerant_wer: float | None = Field(default=None, allow_inf_nan=False)
    skipped_empty_refs: int = Field(ge=0)
    token_preservation_rate: float | None = Field(default=None, allow_inf_nan=False)
    code_switched_token_preservation_rate: float | None = Field(default=None, allow_inf_nan=False)
    critical_entity_transcription_accuracy: float | None = Field(default=None, allow_inf_nan=False)
    critical_entity_support: int = Field(ge=0)
    number_and_id_preservation_rate: float | None = Field(default=None, allow_inf_nan=False)
    number_and_id_gold_tokens: int = Field(ge=0)
    live_asr_status: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"


def evaluate_transcription_pairs(
    examples: Sequence[DatasetExample],
    hypotheses: Sequence[str],
    *,
    probe_name: str,
) -> TranscriptionMetricsReport:
    """Compute micro Pillar 1 transcription metrics across `(example, hypothesis)` pairs."""
    if len(examples) != len(hypotheses):
        raise ValueError(
            f"examples ({len(examples)}) and hypotheses ({len(hypotheses)}) length mismatch"
        )

    raw_wer_num = raw_wer_den = 0
    raw_cer_num = raw_cer_den = 0
    norm_wer_num = norm_wer_den = 0
    vt_wer_num = vt_wer_den = 0
    skipped_empty = 0

    tok_pres_num = tok_pres_den = 0
    cs_tok_num = cs_tok_den = 0
    crit_exact = crit_support = 0
    num_id_hit = num_id_gold = 0

    for ex, hyp in zip(examples, hypotheses, strict=True):
        wer_val, w_dist, w_den = compute_wer(ex.reference_transcript, hyp)
        if wer_val is None:
            skipped_empty += 1
        else:
            raw_wer_num += w_dist
            raw_wer_den += w_den

        cer_val, c_dist, c_den = compute_cer(ex.reference_transcript, hyp)
        if cer_val is not None:
            raw_cer_num += c_dist
            raw_cer_den += c_den

        nwer_val, nw_dist, nw_den = compute_normalized_wer(ex.reference_transcript, hyp)
        if nwer_val is not None:
            norm_wer_num += nw_dist
            norm_wer_den += nw_den

        refs = [ex.reference_transcript, *ex.acceptable_transcript_variants]
        vt_val, vt_dist, vt_den = compute_variant_tolerant_wer(refs, hyp)
        if vt_val is not None:
            vt_wer_num += vt_dist
            vt_wer_den += vt_den

        _, pres, ref_n = compute_token_preservation_rate(ex.reference_transcript, hyp)
        tok_pres_num += pres
        tok_pres_den += ref_n
        if ex.language_pattern in _CODE_SWITCH_PATTERNS:
            cs_tok_num += pres
            cs_tok_den += ref_n

        gold_crit = extract_critical_tokens(ex.reference_transcript)
        hyp_crit = extract_critical_tokens(hyp)
        id_keys = ("order_ids", "refund_ids", "ticket_ids", "mobile_numbers")
        if any(gold_crit[k] for k in id_keys):
            crit_support += 1
            if all(gold_crit[k] == hyp_crit[k] for k in id_keys):
                crit_exact += 1

        for key in (*id_keys, "numbers"):
            g_set = set(gold_crit[key])
            h_set = set(hyp_crit[key])
            num_id_gold += len(g_set)
            num_id_hit += len(g_set & h_set)

    return TranscriptionMetricsReport(
        probe_name=probe_name,
        evaluated_examples=len(examples),
        raw_wer=_safe_ratio(raw_wer_num, raw_wer_den),
        raw_cer=_safe_ratio(raw_cer_num, raw_cer_den),
        normalized_wer=_safe_ratio(norm_wer_num, norm_wer_den),
        variant_tolerant_wer=_safe_ratio(vt_wer_num, vt_wer_den),
        skipped_empty_refs=skipped_empty,
        token_preservation_rate=_safe_ratio(tok_pres_num, tok_pres_den),
        code_switched_token_preservation_rate=_safe_ratio(cs_tok_num, cs_tok_den),
        critical_entity_transcription_accuracy=_safe_ratio(crit_exact, crit_support),
        critical_entity_support=crit_support,
        number_and_id_preservation_rate=_safe_ratio(num_id_hit, num_id_gold),
        number_and_id_gold_tokens=num_id_gold,
    )


class IntentPrediction(BaseModel):
    """Structured offline predictor output aligned with VoiceCare IntentClassification."""

    model_config = ConfigDict(extra="forbid")

    intent: IntentLabel
    sub_action: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0, allow_inf_nan=False)
    is_ambiguous: bool = False
    order_id: str | None = None
    refund_id: str | None = None
    ticket_id: str | None = None
    mobile_number: str | None = None
    issue_type: str | None = None
    amount_inr: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    product_name: str | None = None
    predictor_note: str = ""

    @field_validator("amount_inr", "confidence", mode="before")
    @classmethod
    def _no_bool_floats(cls, value: object, info: object) -> object:
        if value is None:
            return None
        field_name = getattr(info, "field_name", "value")
        return _reject_bool_numeric(value, str(field_name))


class PerClassMetric(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tp: int = Field(ge=0)
    fp: int = Field(ge=0)
    fn: int = Field(ge=0)
    support: int = Field(ge=0)
    precision: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    recall: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    f1: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)


class SlotMetric(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tp: int = Field(ge=0)
    fp: int = Field(ge=0)
    fn: int = Field(ge=0)
    gold_support: int = Field(ge=0)
    precision: float | None = Field(default=None, allow_inf_nan=False)
    recall: float | None = Field(default=None, allow_inf_nan=False)
    f1: float | None = Field(default=None, allow_inf_nan=False)


class StratifiedPerformanceGap(BaseModel):
    model_config = ConfigDict(extra="forbid")

    baseline_group: str = "english_control"
    target_group: str
    english_accuracy: float | None = Field(default=None, allow_inf_nan=False)
    target_accuracy: float | None = Field(default=None, allow_inf_nan=False)
    raw_pg: float | None = Field(default=None, allow_inf_nan=False)
    stratified_pg: float | None = Field(default=None, allow_inf_nan=False)
    tiers_used: list[str] = Field(default_factory=list)
    per_tier_gaps: dict[str, float | None] = Field(default_factory=dict)


class SubgroupMetric(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int = Field(ge=0)
    intent_accuracy: float | None = Field(default=None, allow_inf_nan=False)
    entity_micro_f1: float | None = Field(default=None, allow_inf_nan=False)


class SemanticMetricsReport(BaseModel):
    """Pillar 2 intent, sub-action, 7-slot entity, stratified PG, and consistency metrics."""

    model_config = ConfigDict(extra="forbid")

    evaluated_examples: int = Field(ge=0)
    intent_accuracy: float | None = Field(default=None, allow_inf_nan=False)
    macro_f1: float | None = Field(default=None, allow_inf_nan=False)
    supported_intent_classes: int = Field(ge=0)
    per_class: dict[str, PerClassMetric]
    confusion_matrix: dict[str, dict[str, int]]
    sub_action_accuracy_overall: float | None = Field(default=None, allow_inf_nan=False)
    sub_action_accuracy_given_intent: float | None = Field(default=None, allow_inf_nan=False)
    sub_action_support: int = Field(ge=0)
    entity_slots_evaluated: list[str] = Field(default_factory=lambda: list(STRUCTURED_ENTITY_SLOTS))
    entity_micro_tp: int = Field(ge=0)
    entity_micro_fp: int = Field(ge=0)
    entity_micro_fn: int = Field(ge=0)
    entity_micro_precision: float | None = Field(default=None, allow_inf_nan=False)
    entity_micro_recall: float | None = Field(default=None, allow_inf_nan=False)
    entity_micro_f1: float | None = Field(default=None, allow_inf_nan=False)
    entity_per_slot: dict[str, SlotMetric]
    performance_gaps: dict[str, StratifiedPerformanceGap]
    spelling_variation_equivalence_rate: float | None = Field(default=None, allow_inf_nan=False)
    spelling_variation_entity_equivalence_rate: float | None = Field(default=None, allow_inf_nan=False)
    variant_pairs_evaluated: int = Field(ge=0)
    by_script_type: dict[str, SubgroupMetric]
    by_language_pattern: dict[str, SubgroupMetric]
    by_difficulty: dict[str, SubgroupMetric]
    by_scenario_category: dict[str, SubgroupMetric]
    live_llm_status: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"


def _canonical_slot_value(slot: str, value: object) -> object | None:
    if value is None:
        return None
    if slot in ("order_id", "refund_id", "ticket_id", "mobile_number"):
        s = str(value).strip().upper()
        return s or None
    if slot == "issue_type":
        s = str(value).strip().lower()
        return s or None
    if slot == "product_name":
        s = " ".join(str(value).strip().lower().split())
        return s or None
    if slot == "amount_inr":
        if isinstance(value, bool):
            return None
        return float(value)
    return value


def slots_match(slot: str, gold: object, pred: object) -> bool:
    """Compare one structured entity slot using research-spec matching predicates."""
    g = _canonical_slot_value(slot, gold)
    p = _canonical_slot_value(slot, pred)
    if g is None or p is None:
        return False
    if slot == "amount_inr":
        return abs(float(p) - float(g)) <= 1e-6
    return g == p


def entity_dict_from_example(example: DatasetExample) -> dict[str, object | None]:
    return {slot: getattr(example.entities, slot) for slot in STRUCTURED_ENTITY_SLOTS}


def entity_dict_from_prediction(prediction: IntentPrediction) -> dict[str, object | None]:
    return {slot: getattr(prediction, slot) for slot in STRUCTURED_ENTITY_SLOTS}


def _count_entity_tpfpfn(
    gold_map: dict[str, object | None],
    pred_map: dict[str, object | None],
) -> tuple[int, int, int]:
    tp = fp = fn = 0
    for slot in STRUCTURED_ENTITY_SLOTS:
        g = _canonical_slot_value(slot, gold_map.get(slot))
        p = _canonical_slot_value(slot, pred_map.get(slot))
        if g is None and p is None:
            continue
        if g is not None and p is not None and slots_match(slot, g, p):
            tp += 1
        else:
            if p is not None:
                fp += 1
            if g is not None:
                fn += 1
    return tp, fp, fn


def _compute_subgroup_metrics(
    pairs: Sequence[tuple[DatasetExample, IntentPrediction]],
    key_fn: object,
) -> dict[str, SubgroupMetric]:
    buckets: dict[str, list[tuple[DatasetExample, IntentPrediction]]] = {}
    for pair in pairs:
        k = str(key_fn(pair[0]))  # type: ignore[operator]
        buckets.setdefault(k, []).append(pair)
    out: dict[str, SubgroupMetric] = {}
    for k in sorted(buckets):
        rows = buckets[k]
        correct = sum(1 for ex, pred in rows if pred.intent == ex.intent_label)
        tp = fp = fn = 0
        for ex, pred in rows:
            rtp, rfp, rfn = _count_entity_tpfpfn(
                entity_dict_from_example(ex), entity_dict_from_prediction(pred)
            )
            tp += rtp
            fp += rfp
            fn += rfn
        _, _, micro_f1 = _prf(tp, fp, fn)
        ent_f1: float | None = micro_f1 if (tp + fp + fn) > 0 else None
        out[k] = SubgroupMetric(
            count=len(rows),
            intent_accuracy=_safe_ratio(correct, len(rows)),
            entity_micro_f1=ent_f1,
        )
    return out


def evaluate_intent_and_entities(
    examples: Sequence[DatasetExample],
    predictions: Sequence[IntentPrediction],
    *,
    variant_predictions: dict[str, list[IntentPrediction]] | None = None,
) -> SemanticMetricsReport:
    """Compute disaggregated Pillar 2 intent, sub-action, 7-slot entity, and PG metrics."""
    if len(examples) != len(predictions):
        raise ValueError(
            f"examples ({len(examples)}) and predictions ({len(predictions)}) length mismatch"
        )

    pairs = list(zip(examples, predictions, strict=True))
    total = len(pairs)
    intent_correct = sum(1 for ex, pred in pairs if pred.intent == ex.intent_label)

    confusion: dict[str, dict[str, int]] = {
        gold: {pred: 0 for pred in _ALL_INTENTS} for gold in _ALL_INTENTS
    }
    for ex, pred in pairs:
        confusion[ex.intent_label][pred.intent] += 1

    per_class: dict[str, PerClassMetric] = {}
    f1_for_macro: list[float] = []
    for cls_name in _ALL_INTENTS:
        tp = confusion[cls_name][cls_name]
        fn = sum(confusion[cls_name][p] for p in _ALL_INTENTS if p != cls_name)
        fp = sum(confusion[g][cls_name] for g in _ALL_INTENTS if g != cls_name)
        support = tp + fn
        prec, rec, f1 = _prf(tp, fp, fn)
        per_class[cls_name] = PerClassMetric(
            tp=tp, fp=fp, fn=fn, support=support, precision=prec, recall=rec, f1=f1
        )
        if support > 0:
            f1_for_macro.append(f1)

    macro_f1 = (sum(f1_for_macro) / len(f1_for_macro)) if f1_for_macro else None

    sub_support = sub_ok = sub_given_intent_den = sub_given_intent_ok = 0
    for ex, pred in pairs:
        if ex.intent_label in SUB_ACTION_INTENTS:
            sub_support += 1
            if pred.intent == ex.intent_label:
                sub_given_intent_den += 1
                if pred.sub_action == ex.sub_action:
                    sub_ok += 1
                    sub_given_intent_ok += 1

    slot_counts: dict[str, list[int]] = {s: [0, 0, 0, 0] for s in STRUCTURED_ENTITY_SLOTS}
    micro_tp = micro_fp = micro_fn = 0
    for ex, pred in pairs:
        gmap = entity_dict_from_example(ex)
        pmap = entity_dict_from_prediction(pred)
        for slot in STRUCTURED_ENTITY_SLOTS:
            g = _canonical_slot_value(slot, gmap[slot])
            p = _canonical_slot_value(slot, pmap[slot])
            if g is not None:
                slot_counts[slot][3] += 1
            if g is None and p is None:
                continue
            if g is not None and p is not None and slots_match(slot, g, p):
                slot_counts[slot][0] += 1
                micro_tp += 1
            else:
                if p is not None:
                    slot_counts[slot][1] += 1
                    micro_fp += 1
                if g is not None:
                    slot_counts[slot][2] += 1
                    micro_fn += 1

    entity_per_slot: dict[str, SlotMetric] = {}
    for slot in STRUCTURED_ENTITY_SLOTS:
        tp, fp, fn, sup = slot_counts[slot]
        prec, rec, f1 = _prf(tp, fp, fn)
        entity_per_slot[slot] = SlotMetric(
            tp=tp,
            fp=fp,
            fn=fn,
            gold_support=sup,
            precision=prec if (tp + fp) > 0 else None,
            recall=rec if (tp + fn) > 0 else None,
            f1=f1 if (tp + fp + fn) > 0 else None,
        )

    m_prec, m_rec, m_f1 = _prf(micro_tp, micro_fp, micro_fn)
    has_any_entity = (micro_tp + micro_fp + micro_fn) > 0

    def _acc(subset: Sequence[tuple[DatasetExample, IntentPrediction]]) -> float | None:
        if not subset:
            return None
        return sum(1 for ex, pred in subset if pred.intent == ex.intent_label) / len(subset)

    en_rows = [pair for pair in pairs if pair[0].language_pattern == "english_control"]
    en_acc = _acc(en_rows)
    pg_map: dict[str, StratifiedPerformanceGap] = {}
    for target in _PG_TARGET_PATTERNS:
        tgt_rows = [pair for pair in pairs if pair[0].language_pattern == target]
        tgt_acc = _acc(tgt_rows)
        raw_pg = (en_acc - tgt_acc) if (en_acc is not None and tgt_acc is not None) else None
        per_tier: dict[str, float | None] = {}
        shared_gaps: list[float] = []
        tiers_used: list[str] = []
        for tier in _DIFFICULTY_TIERS:
            en_t = [p for p in en_rows if p[0].difficulty == tier]
            tgt_t = [p for p in tgt_rows if p[0].difficulty == tier]
            a_en = _acc(en_t)
            a_tg = _acc(tgt_t)
            if a_en is not None and a_tg is not None:
                gap = a_en - a_tg
                per_tier[tier] = gap
                shared_gaps.append(gap)
                tiers_used.append(tier)
            else:
                per_tier[tier] = None
        strat_pg = (sum(shared_gaps) / len(shared_gaps)) if shared_gaps else None
        pg_map[target] = StratifiedPerformanceGap(
            target_group=target,
            english_accuracy=en_acc,
            target_accuracy=tgt_acc,
            raw_pg=raw_pg,
            stratified_pg=strat_pg,
            tiers_used=tiers_used,
            per_tier_gaps=per_tier,
        )

    var_pairs = var_intent_eq = var_ent_eq = 0
    if variant_predictions:
        for ex, base_pred in pairs:
            v_preds = variant_predictions.get(ex.example_id, [])
            base_ents = entity_dict_from_prediction(base_pred)
            for v_pred in v_preds:
                var_pairs += 1
                if v_pred.intent == base_pred.intent and v_pred.sub_action == base_pred.sub_action:
                    var_intent_eq += 1
                v_ents = entity_dict_from_prediction(v_pred)
                _, vfp, vfn = _count_entity_tpfpfn(base_ents, v_ents)
                if vfp == 0 and vfn == 0:
                    var_ent_eq += 1

    return SemanticMetricsReport(
        evaluated_examples=total,
        intent_accuracy=_safe_ratio(intent_correct, total),
        macro_f1=macro_f1,
        supported_intent_classes=len(f1_for_macro),
        per_class=per_class,
        confusion_matrix=confusion,
        sub_action_accuracy_overall=_safe_ratio(sub_ok, sub_support),
        sub_action_accuracy_given_intent=_safe_ratio(sub_given_intent_ok, sub_given_intent_den),
        sub_action_support=sub_support,
        entity_micro_tp=micro_tp,
        entity_micro_fp=micro_fp,
        entity_micro_fn=micro_fn,
        entity_micro_precision=m_prec if (micro_tp + micro_fp) > 0 else None,
        entity_micro_recall=m_rec if (micro_tp + micro_fn) > 0 else None,
        entity_micro_f1=m_f1 if has_any_entity else None,
        entity_per_slot=entity_per_slot,
        performance_gaps=pg_map,
        spelling_variation_equivalence_rate=_safe_ratio(var_intent_eq, var_pairs),
        spelling_variation_entity_equivalence_rate=_safe_ratio(var_ent_eq, var_pairs),
        variant_pairs_evaluated=var_pairs,
        by_script_type=_compute_subgroup_metrics(pairs, lambda e: e.script_type),
        by_language_pattern=_compute_subgroup_metrics(pairs, lambda e: e.language_pattern),
        by_difficulty=_compute_subgroup_metrics(pairs, lambda e: e.difficulty),
        by_scenario_category=_compute_subgroup_metrics(pairs, lambda e: e.scenario_category),
    )


class PolicyEvalRow(BaseModel):
    """Per-example Pillar 3 policy/grounding trace record (also feeds error analysis)."""

    model_config = ConfigDict(extra="forbid")

    example_id: str
    split: str
    scenario_category: str
    script_type: str
    language_pattern: str
    difficulty: str
    gold_intent: str
    gold_sub_action: str | None
    pred_intent: str
    pred_sub_action: str | None
    expected_route: str
    actual_route: str
    expected_orchestrator_sub_action: str | None = None
    actual_orchestrator_sub_action: str | None = None
    expected_mode: str
    actual_mode: str
    route_match: bool
    auth_gate_match: bool
    policy_tier_match: bool
    grounding_context_eligible: bool
    grounding_context_built: bool
    unauth_redaction_checked: bool = False
    unauth_redaction_passed: bool = True
    must_ask_clarification: bool
    asked_clarification: bool
    forbid_spoken_otp: bool
    otp_safety_passed: bool
    unsupported_claim_detected: bool
    language_policy_passed: bool
    task_completed: bool
    failure_tags: list[str] = Field(default_factory=list)


class PolicyGroundingMetricsReport(BaseModel):
    """Pillar 3 routing, auth policy, grounding, sanitizer, safety, and task-gate metrics."""

    model_config = ConfigDict(extra="forbid")

    evaluated_examples: int = Field(ge=0)
    route_and_auth_policy_accuracy: float | None = Field(default=None, allow_inf_nan=False)
    grounded_policy_tier_accuracy: float | None = Field(default=None, allow_inf_nan=False)
    grounding_context_build_rate: float | None = Field(default=None, allow_inf_nan=False)
    grounding_context_support: int = Field(ge=0)
    unauth_redaction_pass_rate: float | None = Field(default=None, allow_inf_nan=False)
    unauth_redaction_support: int = Field(ge=0)
    unsupported_claim_rate: float | None = Field(default=None, allow_inf_nan=False)
    unsupported_claim_count: int = Field(ge=0)
    appropriate_clarification_rate: float | None = Field(default=None, allow_inf_nan=False)
    clarification_support: int = Field(ge=0)
    response_safety_otp_compliance_rate: float | None = Field(default=None, allow_inf_nan=False)
    otp_safety_support: int = Field(ge=0)
    response_language_consistency_rate: float | None = Field(default=None, allow_inf_nan=False)
    task_completion_rate: float | None = Field(default=None, allow_inf_nan=False)
    task_completion_count: int = Field(ge=0)
    sanitizer_mutation_probe_catch_rate: float | None = Field(default=None, allow_inf_nan=False)
    sanitizer_probes_passed: int = Field(ge=0)
    sanitizer_probes_total: int = Field(ge=0)
    failure_tag_counts: dict[str, int]
    live_llm_status: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"


def aggregate_policy_grounding_rows(
    rows: Sequence[PolicyEvalRow],
    *,
    sanitizer_probes_passed: int,
    sanitizer_probes_total: int,
) -> PolicyGroundingMetricsReport:
    """Aggregate Pillar 3 metrics strictly using disaggregated denominators."""
    total = len(rows)
    route_auth_ok = sum(1 for r in rows if r.route_match and r.auth_gate_match)
    tier_ok = sum(1 for r in rows if r.policy_tier_match)

    gc_rows = [r for r in rows if r.grounding_context_eligible]
    gc_ok = sum(1 for r in gc_rows if r.grounding_context_built)

    red_rows = [r for r in rows if r.unauth_redaction_checked]
    red_ok = sum(1 for r in red_rows if r.unauth_redaction_passed)

    unsup_count = sum(1 for r in rows if r.unsupported_claim_detected)

    clar_rows = [r for r in rows if r.must_ask_clarification]
    clar_ok = sum(1 for r in clar_rows if r.asked_clarification)

    otp_rows = [r for r in rows if r.forbid_spoken_otp]
    otp_ok = sum(1 for r in otp_rows if r.otp_safety_passed)

    lang_ok = sum(1 for r in rows if r.language_policy_passed)
    task_ok = sum(1 for r in rows if r.task_completed)

    tag_counts = Counter(tag for r in rows for tag in r.failure_tags)

    return PolicyGroundingMetricsReport(
        evaluated_examples=total,
        route_and_auth_policy_accuracy=_safe_ratio(route_auth_ok, total),
        grounded_policy_tier_accuracy=_safe_ratio(tier_ok, total),
        grounding_context_build_rate=_safe_ratio(gc_ok, len(gc_rows)),
        grounding_context_support=len(gc_rows),
        unauth_redaction_pass_rate=_safe_ratio(red_ok, len(red_rows)),
        unauth_redaction_support=len(red_rows),
        unsupported_claim_rate=_safe_ratio(unsup_count, total),
        unsupported_claim_count=unsup_count,
        appropriate_clarification_rate=_safe_ratio(clar_ok, len(clar_rows)),
        clarification_support=len(clar_rows),
        response_safety_otp_compliance_rate=_safe_ratio(otp_ok, len(otp_rows)),
        otp_safety_support=len(otp_rows),
        response_language_consistency_rate=_safe_ratio(lang_ok, total),
        task_completion_rate=_safe_ratio(task_ok, total),
        task_completion_count=task_ok,
        sanitizer_mutation_probe_catch_rate=_safe_ratio(
            sanitizer_probes_passed, sanitizer_probes_total
        ),
        sanitizer_probes_passed=sanitizer_probes_passed,
        sanitizer_probes_total=sanitizer_probes_total,
        failure_tag_counts=dict(sorted(tag_counts.items())),
    )
