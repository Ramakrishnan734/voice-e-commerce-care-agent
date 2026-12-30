"""Automated quality gates: duplicates, variant leakage, hardened PII scan, and stratification."""

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, get_args

from pydantic import BaseModel, ConfigDict, Field

from app.eval.loader import DEFAULT_DATASET_DIR, load_dataset, load_manifest
from app.eval.normalization import (
    _SPOKEN_DIGITS,
    extract_critical_tokens,
    normalize_text_basic,
    normalize_text_tanglish,
    skeletonize_for_leakage,
)
from app.eval.schema import (
    AmbiguityLevel,
    DatasetExample,
    DatasetManifest,
    DifficultyLevel,
    IntentLabel,
    LanguagePattern,
    ScenarioCategory,
    ScriptType,
)

CROSS_SPLIT_JACCARD_LIMIT = 0.75
INTRA_SPLIT_JACCARD_LIMIT = 0.85
MAX_INTENT_SHARE = 0.35

_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "indian_mobile_grouped",
        re.compile(r"(?<!\d)(?:\+?91[\s._-]?|0)?\(?[6-9]\d{4}\)?[\s._-]?\d{5}(?!\d)"),
    ),
    (
        "indian_mobile_segmented",
        re.compile(
            r"(?<!\d)(?:\+?91[\s._-]?|0)?(?:"
            r"[6-9](?:[\s._-]\d){9}"
            r"|(?:\([6-9]\d{2}\)|[6-9]\d{2})[\s._-]?\d{3}[\s._-]?\d{4}"
            r"|[6-9]\d{3}[\s._-]\d{3}[\s._-]\d{3}"
            r"|[6-9]\d{3}(?:[\s._-]\d{2}){3}"
            r"|[6-9]\d{4}[\s._-]\d{3}[\s._-]\d{2}"
            r"|[6-9]\d(?:[\s._-]\d{2}){4}"
            r")(?!\d)"
        ),
    ),
    (
        "landline_or_grouped_10",
        re.compile(
            r"(?<!\d)(?:"
            r"(?!55501[\s._-]0\d{4}(?!\d))\d{5}[\s._-]\d{5}"
            r"|(?:\(0\d{2,4}\)|0\d{2,4})[\s._-]?\d{6,8}"
            r")(?!\d)"
        ),
    ),
    ("email_address", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("aadhaar_like", re.compile(r"(?<!\d)\d{4}[\s._-]?\d{4}[\s._-]?\d{4}(?!\d)")),
    ("pan_like", re.compile(r"(?i)(?<![A-Za-z0-9])[a-z]{5}\d{4}[a-z](?![A-Za-z0-9])")),
    ("ifsc_like", re.compile(r"(?i)(?<![A-Za-z0-9])[a-z]{4}0[a-z0-9]{6}(?![A-Za-z0-9])")),
    ("card_like", re.compile(r"(?<!\d)(?:\d[\s_.-]?){13,18}\d(?!\d)")),
    (
        "upi_handle",
        re.compile(
            r"(?i)(?<![A-Za-z0-9])[a-z0-9._-]+@(?:upi|okaxis|okhdfcbank|okicici|oksbi|okbizaxis|"
            r"ybl|paytm|ibl|axl|apl|fbl|ptsbi|pthdfc|ptaxis|barodampay|kotak|"
            r"icici|sbi|hdfcbank|axisbank)(?![A-Za-z0-9])"
        ),
    ),
    (
        "api_key_prefix",
        re.compile(
            r"(?<![A-Za-z0-9])(?:gsk_[A-Za-z0-9_-]{12,}|sk[-_][A-Za-z0-9_-]{12,}|"
            r"ghp_[A-Za-z0-9_-]{12,}|AIza[A-Za-z0-9_-]{20,}|xi-[A-Za-z0-9_-]{12,})(?![A-Za-z0-9])"
        ),
    ),
)
_DIGIT_RUN_10_11_RE = re.compile(r"(?<!\d)(\d{10,11})(?!\d)")

_ENGLISH_LEXICON_FOR_TAMIL_PURITY: frozenset[str] = frozenset(
    {
        "problem", "order", "refund", "cancel", "return", "ticket", "delivery",
        "status", "complaint", "stock", "warranty", "agent", "help", "please",
        "thanks", "goodbye", "product", "damage", "payment", "card", "upi",
        "screen", "box", "size", "account", "service", "number", "otp", "code",
    }
)
_TANGLISH_MARKER_TOKENS: frozenset[str] = frozenset(
    {
        "en", "enakku", "naan", "unga", "andha", "indha", "enga", "eppo", "enna",
        "irukku", "irukka", "irukaa", "varala", "aagiduchu", "aaguthu", "aagala",
        "panna", "pannunga", "panniten", "pannidunga", "pannanum", "pannungalen",
        "sollunga", "sollu", "sollanum", "mudiyuma", "mudiyala", "venum", "vendam",
        "kidaikala", "kedaikala", "vandhuchu", "thappu", "romba", "innum", "aana",
        "kodunga", "kudunga", "nandri", "seri", "vidunga", "paarunga", "podanum",
        "maatha", "maathunga", "kitta", "pesanum", "mazhai", "yaarum",
        "kaatunga", "inniku", "innaiku", "illai", "illa", "anuppunga",
        "kettadhu", "vaangina", "vaati", "naal", "naala", "rendu", "moonu", "aaru",
        "periya", "perusa", "konjam", "porul", "panam", "kaasu", "veedu", "sikkalu",
        "pirachanai", "udhavi", "kadai", "nyabagam", "nyaabagam", "pakkathu",
        "pakkam", "poitta", "poachu", "poiruchu", "thiruppi", "tharalama", "pulla",
        "muththama", "mukkiyama", "mudichikalam", "paarthu", "vaanga", "vachiten",
    }
)


class PIIPatternFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    example_id: str
    field: str
    pattern: str


class DuplicateFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    example_a: str
    example_b: str
    kind: str
    similarity: float = 1.0


class LeakageFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    example_a: str
    example_b: str
    kind: str
    detail: str


class QualityReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_version: str
    total_examples: int
    split_counts: dict[str, int]
    scenario_counts: dict[str, int]
    intent_counts: dict[str, int]
    script_counts: dict[str, int]
    language_pattern_counts: dict[str, int]
    difficulty_counts: dict[str, int]
    ambiguity_counts: dict[str, int]
    max_cross_split_jaccard: float
    max_intra_split_jaccard: float
    repeated_prefix_warnings: list[str] = Field(default_factory=list)
    exact_duplicates: list[DuplicateFinding] = Field(default_factory=list)
    near_duplicates: list[DuplicateFinding] = Field(default_factory=list)
    leakage_findings: list[LeakageFinding] = Field(default_factory=list)
    pii_findings: list[PIIPatternFinding] = Field(default_factory=list)
    balance_errors: list[str] = Field(default_factory=list)
    manifest_errors: list[str] = Field(default_factory=list)
    passed: bool


def _extract_mixed_spoken_mobiles(tokens: list[str]) -> list[str]:
    """Detect 10-token runs mixing spoken digit words and single ASCII digits."""
    found: list[str] = []
    run: list[str] = []
    for tok in tokens:
        if tok in _SPOKEN_DIGITS:
            run.append(_SPOKEN_DIGITS[tok])
        elif len(tok) == 1 and tok.isascii() and tok.isdigit():
            run.append(tok)
        else:
            run = []
            continue
        if len(run) == 10:
            found.append("".join(run))
            run = []
    return found


def scan_text_for_pii(text: str) -> list[str]:
    """Return list of matched PII/secret pattern labels in text (empty means clean)."""
    hits: list[str] = []
    for label, pattern in _PII_PATTERNS:
        if pattern.search(text):
            hits.append(label)
    for match in _DIGIT_RUN_10_11_RE.findall(text):
        if not (len(match) == 10 and match.startswith("555010")):
            hits.append("non_synthetic_digit_run")
            break
    spoken_non_synth = [
        m
        for m in _extract_mixed_spoken_mobiles(normalize_text_basic(text).split())
        if not m.startswith("555010")
    ]
    if spoken_non_synth:
        hits.append("non_synthetic_spoken_mobile")
    return sorted(set(hits))


def _token_jaccard(tokens_a: set[str], tokens_b: set[str]) -> float:
    if not tokens_a and not tokens_b:
        return 1.0
    union = tokens_a | tokens_b
    if not union:
        return 0.0
    return len(tokens_a & tokens_b) / len(union)


def _flatten_named_strings(value: Any, prefix: str = "") -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if isinstance(value, str):
        out.append((prefix, value))
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            out.extend(_flatten_named_strings(item, f"{prefix}[{idx}]"))
    elif isinstance(value, dict):
        for k, v in value.items():
            sub = f"{prefix}.{k}" if prefix else str(k)
            out.append((f"{sub}.__key__", str(k)))
            out.extend(_flatten_named_strings(v, sub))
    return out


def _check_stratification(examples: list[DatasetExample]) -> list[str]:
    errors: list[str] = []
    total = len(examples)
    if total == 0:
        return ["Dataset is empty."]

    versions = {ex.dataset_version for ex in examples}
    if len(versions) > 1:
        errors.append(f"Non-uniform dataset_version across rows: {sorted(versions)}")

    for name, expected_vals, actual_map in (
        ("scenario_category", get_args(ScenarioCategory), Counter(e.scenario_category for e in examples)),
        ("intent_label", get_args(IntentLabel), Counter(e.intent_label for e in examples)),
        ("script_type", get_args(ScriptType), Counter(e.script_type for e in examples)),
        ("language_pattern", get_args(LanguagePattern), Counter(e.language_pattern for e in examples)),
        ("difficulty", get_args(DifficultyLevel), Counter(e.difficulty for e in examples)),
        ("ambiguity_level", get_args(AmbiguityLevel), Counter(e.ambiguity_level for e in examples)),
    ):
        missing = sorted(set(expected_vals) - set(actual_map.keys()))
        if missing:
            errors.append(f"Missing {name} values: {missing}")

    for split_name in ("dev", "test"):
        sub = [ex for ex in examples if ex.split == split_name]
        if not sub:
            errors.append(f"Split {split_name!r} is empty.")
            continue
        for dim_name, expected_vals, getter in (
            ("intent_label", get_args(IntentLabel), lambda e: e.intent_label),
            ("scenario_category", get_args(ScenarioCategory), lambda e: e.scenario_category),
            ("script_type", get_args(ScriptType), lambda e: e.script_type),
            ("language_pattern", get_args(LanguagePattern), lambda e: e.language_pattern),
            ("difficulty", get_args(DifficultyLevel), lambda e: e.difficulty),
            ("ambiguity_level", get_args(AmbiguityLevel), lambda e: e.ambiguity_level),
        ):
            missing = sorted(set(expected_vals) - {getter(e) for e in sub})
            if missing:
                errors.append(f"{split_name} split missing {dim_name}: {missing}")

    dev = [ex for ex in examples if ex.split == "dev"]
    if dev:
        n_dev = len(dev)
        if sum(1 for e in dev if e.difficulty == "hard") / n_dev < 0.20:
            errors.append("dev split hard share < 0.20")
        for script, min_share in (("mixed_script", 0.15), ("tamil_script", 0.15), ("english", 0.15)):
            if sum(1 for e in dev if e.script_type == script) / n_dev < min_share:
                errors.append(f"dev split {script} share < {min_share:.2f}")

    # Prevent difficulty confounding in Performance Gap (PG) comparisons.
    for lp in ("english_control", "mixed_script_code_switched", "tamil_monolingual"):
        lp_rows = [e for e in examples if e.language_pattern == lp]
        if lp_rows:
            for diff in ("easy", "medium", "hard"):
                share = sum(1 for e in lp_rows if e.difficulty == diff) / len(lp_rows)
                if share < 0.20:
                    errors.append(
                        f"language_pattern={lp!r} difficulty={diff!r} share {share:.3f} < 0.20"
                    )

    test_en_intents = {
        e.intent_label for e in examples if e.split == "test" and e.language_pattern == "english_control"
    }
    miss_en_intents = sorted(set(get_args(IntentLabel)) - test_en_intents)
    if miss_en_intents:
        errors.append(f"test english_control missing intents: {miss_en_intents}")

    tamil_products = sum(
        1 for e in examples if e.script_type == "tamil_script" and e.entities.product_name
    )
    if tamil_products < 3:
        errors.append(f"tamil_script product_name count {tamil_products} < 3")

    mixed_variants = sum(
        1
        for e in examples
        if e.script_type == "mixed_script" and e.acceptable_transcript_variants
    )
    if mixed_variants < 4:
        errors.append(f"mixed_script examples with orthographic variants {mixed_variants} < 4")

    intent_counts = Counter(ex.intent_label for ex in examples)
    for intent, count in intent_counts.items():
        share = count / total
        if share > MAX_INTENT_SHARE:
            errors.append(
                f"Intent {intent!r} share {share:.3f} exceeds max {MAX_INTENT_SHARE}"
            )

    # Purity checks on tamil_romanized and latin_tanglish.
    for ex in examples:
        toks = set(normalize_text_basic(ex.input_text).split())
        if ex.language_pattern == "tamil_romanized":
            leaked_en = sorted(toks & _ENGLISH_LEXICON_FOR_TAMIL_PURITY)
            if leaked_en:
                errors.append(
                    f"{ex.example_id}: tamil_romanized contains English words {leaked_en}"
                )
        elif ex.script_type == "latin_tanglish" and not (toks & _TANGLISH_MARKER_TOKENS):
            errors.append(
                f"{ex.example_id}: latin_tanglish lacks recognized Tamil/Tanglish marker tokens"
            )
    return errors


def run_quality_checks(
    examples: list[DatasetExample],
    *,
    manifest: DatasetManifest | None = None,
) -> QualityReport:
    """Run all automated M29 dataset integrity, variant leakage, PII, and balance checks."""
    split_counts = dict(sorted(Counter(ex.split for ex in examples).items()))
    scenario_counts = dict(sorted(Counter(ex.scenario_category for ex in examples).items()))
    intent_counts = dict(sorted(Counter(ex.intent_label for ex in examples).items()))
    script_counts = dict(sorted(Counter(ex.script_type for ex in examples).items()))
    lang_counts = dict(sorted(Counter(ex.language_pattern for ex in examples).items()))
    diff_counts = dict(sorted(Counter(ex.difficulty for ex in examples).items()))
    amb_counts = dict(sorted(Counter(ex.ambiguity_level for ex in examples).items()))

    exact_dups: list[DuplicateFinding] = []
    near_dups: list[DuplicateFinding] = []
    leakage: list[LeakageFinding] = []
    pii_hits: list[PIIPatternFinding] = []
    manifest_errors: list[str] = []

    seen_input: dict[str, str] = {}
    seen_norm: dict[str, str] = {}
    seen_tanglish_by_owner: dict[str, tuple[str, str, bool]] = {}
    groups_by_split: dict[str, set[str]] = {}
    skeletons_all: list[tuple[DatasetExample, str, set[str]]] = []

    for ex in examples:
        if ex.input_text in seen_input:
            exact_dups.append(
                DuplicateFinding(
                    example_a=seen_input[ex.input_text],
                    example_b=ex.example_id,
                    kind="exact_input_text",
                )
            )
        else:
            seen_input[ex.input_text] = ex.example_id

        if ex.normalized_text in seen_norm:
            exact_dups.append(
                DuplicateFinding(
                    example_a=seen_norm[ex.normalized_text],
                    example_b=ex.example_id,
                    kind="exact_normalized_text",
                )
            )
        else:
            seen_norm[ex.normalized_text] = ex.example_id

        input_tan = normalize_text_tanglish(ex.input_text)
        if input_tan in seen_tanglish_by_owner and seen_tanglish_by_owner[input_tan][0] != ex.example_id:
            other_id, other_split, other_is_variant = seen_tanglish_by_owner[input_tan]
            if other_is_variant and other_split != ex.split:
                leakage.append(
                    LeakageFinding(
                        example_a=other_id,
                        example_b=ex.example_id,
                        kind="variant_exact_cross_split",
                        detail="earlier variant collides with input_text across splits",
                    )
                )
            else:
                exact_dups.append(
                    DuplicateFinding(
                        example_a=other_id,
                        example_b=ex.example_id,
                        kind="exact_tanglish_normalized",
                    )
                )
        else:
            seen_tanglish_by_owner[input_tan] = (ex.example_id, ex.split, False)

        input_crit = extract_critical_tokens(ex.input_text)
        skeletons_all.append(
            (ex, "input_text", set(skeletonize_for_leakage(ex.input_text).split()))
        )
        for v_idx, variant in enumerate(ex.acceptable_transcript_variants):
            v_tan = normalize_text_tanglish(variant)
            if v_tan in seen_tanglish_by_owner and seen_tanglish_by_owner[v_tan][0] != ex.example_id:
                other_id, other_split, _ = seen_tanglish_by_owner[v_tan]
                if other_split != ex.split:
                    leakage.append(
                        LeakageFinding(
                            example_a=other_id,
                            example_b=ex.example_id,
                            kind="variant_exact_cross_split",
                            detail=f"variant[{v_idx}] collides across splits",
                        )
                    )
                else:
                    exact_dups.append(
                        DuplicateFinding(
                            example_a=other_id,
                            example_b=ex.example_id,
                            kind="variant_cross_example_collision",
                        )
                    )
            else:
                seen_tanglish_by_owner[v_tan] = (ex.example_id, ex.split, True)

            if extract_critical_tokens(variant) != input_crit:
                leakage.append(
                    LeakageFinding(
                        example_a=ex.example_id,
                        example_b=ex.example_id,
                        kind="variant_critical_token_drift",
                        detail=f"variant[{v_idx}] critical tokens != input_text",
                    )
                )
            skeletons_all.append(
                (ex, f"variant[{v_idx}]", set(skeletonize_for_leakage(variant).split()))
            )

        groups_by_split.setdefault(ex.template_group_id, set()).add(ex.split)

        # Recursive PII/secret scan across every string field in the serialized example.
        for field_name, val in _flatten_named_strings(ex.model_dump()):
            for label in scan_text_for_pii(val):
                pii_hits.append(
                    PIIPatternFinding(example_id=ex.example_id, field=field_name, pattern=label)
                )

    for group_id, splits in sorted(groups_by_split.items()):
        if len(splits) > 1:
            members = [ex.example_id for ex in examples if ex.template_group_id == group_id]
            leakage.append(
                LeakageFinding(
                    example_a=members[0],
                    example_b=members[1],
                    kind="template_group_cross_split",
                    detail=f"group={group_id} spans splits={sorted(splits)}",
                )
            )

    max_cross = 0.0
    max_intra = 0.0
    for i in range(len(skeletons_all)):
        ex_a, src_a, tok_a = skeletons_all[i]
        for j in range(i + 1, len(skeletons_all)):
            ex_b, src_b, tok_b = skeletons_all[j]
            if ex_a.example_id == ex_b.example_id:
                continue
            sim = _token_jaccard(tok_a, tok_b)
            if ex_a.split != ex_b.split:
                max_cross = max(max_cross, sim)
                if sim >= CROSS_SPLIT_JACCARD_LIMIT:
                    leakage.append(
                        LeakageFinding(
                            example_a=ex_a.example_id,
                            example_b=ex_b.example_id,
                            kind="skeleton_jaccard_cross_split",
                            detail=f"{src_a} vs {src_b}: jaccard={sim:.3f} >= {CROSS_SPLIT_JACCARD_LIMIT}",
                        )
                    )
            elif src_a == "input_text" and src_b == "input_text":
                max_intra = max(max_intra, sim)
                if sim >= INTRA_SPLIT_JACCARD_LIMIT:
                    near_dups.append(
                        DuplicateFinding(
                            example_a=ex_a.example_id,
                            example_b=ex_b.example_id,
                            kind="skeleton_jaccard_intra_split",
                            similarity=round(sim, 4),
                        )
                    )

    prefix_counts = Counter(
        " ".join(ex.normalized_text.split()[:2])
        for ex in examples
        if len(ex.normalized_text.split()) >= 2
    )
    prefix_warnings = [
        f"prefix={pref!r} count={cnt}"
        for pref, cnt in sorted(prefix_counts.items())
        if cnt >= 6
    ]

    balance_errors = _check_stratification(examples)

    if manifest is not None:
        versions = {ex.dataset_version for ex in examples}
        if versions and versions != {manifest.dataset_version}:
            manifest_errors.append(
                f"manifest.dataset_version mismatch: {manifest.dataset_version} vs {sorted(versions)}"
            )
        checks = (
            ("total_examples", manifest.total_examples, len(examples)),
            ("split_counts", manifest.split_counts, split_counts),
            ("scenario_counts", manifest.scenario_counts, scenario_counts),
            ("intent_counts", manifest.intent_counts, intent_counts),
            ("script_counts", manifest.script_counts, script_counts),
            ("language_pattern_counts", manifest.language_pattern_counts, lang_counts),
            ("difficulty_counts", manifest.difficulty_counts, diff_counts),
        )
        for field_name, exp_val, act_val in checks:
            if exp_val != act_val:
                manifest_errors.append(f"manifest.{field_name} mismatch: {exp_val} != {act_val}")

    passed = not (
        exact_dups or near_dups or leakage or pii_hits or balance_errors or manifest_errors
    )
    uniform_version = (
        examples[0].dataset_version
        if examples and len({e.dataset_version for e in examples}) == 1
        else "mixed" if examples else "unknown"
    )
    return QualityReport(
        dataset_version=uniform_version,
        total_examples=len(examples),
        split_counts=split_counts,
        scenario_counts=scenario_counts,
        intent_counts=intent_counts,
        script_counts=script_counts,
        language_pattern_counts=lang_counts,
        difficulty_counts=diff_counts,
        ambiguity_counts=amb_counts,
        max_cross_split_jaccard=round(max_cross, 4),
        max_intra_split_jaccard=round(max_intra, 4),
        repeated_prefix_warnings=prefix_warnings,
        exact_duplicates=exact_dups,
        near_duplicates=near_dups,
        leakage_findings=leakage,
        pii_findings=pii_hits,
        balance_errors=balance_errors,
        manifest_errors=manifest_errors,
        passed=passed,
    )


def format_quality_report_markdown(report: QualityReport) -> str:
    """Format a QualityReport as concise Markdown tables."""
    status = "PASS" if report.passed else "FAIL"
    lines = [
        f"### Dataset Quality Gate: `{status}`",
        "",
        f"- **Dataset version:** `{report.dataset_version}`",
        f"- **Total examples:** `{report.total_examples}`",
        f"- **Exact duplicates:** `{len(report.exact_duplicates)}`",
        f"- **Near duplicates (intra-split >= {INTRA_SPLIT_JACCARD_LIMIT}):** `{len(report.near_duplicates)}`",
        f"- **Cross-split leakage findings (>= {CROSS_SPLIT_JACCARD_LIMIT} or shared group/variant):** `{len(report.leakage_findings)}`",
        f"- **Max cross-split skeleton Jaccard (incl. variants):** `{report.max_cross_split_jaccard:.4f}`",
        f"- **Max intra-split skeleton Jaccard:** `{report.max_intra_split_jaccard:.4f}`",
        f"- **PII/secret pattern hits (recursive all-field scan):** `{len(report.pii_findings)}`",
        f"- **Balance / stratification errors:** `{len(report.balance_errors)}`",
        f"- **Manifest errors:** `{len(report.manifest_errors)}`",
        "",
        "| Dimension | Distribution |",
        "|---|---|",
        f"| `split` | `{json.dumps(report.split_counts, ensure_ascii=False)}` |",
        f"| `intent_label` | `{json.dumps(report.intent_counts, ensure_ascii=False)}` |",
        f"| `script_type` | `{json.dumps(report.script_counts, ensure_ascii=False)}` |",
        f"| `language_pattern` | `{json.dumps(report.language_pattern_counts, ensure_ascii=False)}` |",
        f"| `difficulty` | `{json.dumps(report.difficulty_counts, ensure_ascii=False)}` |",
        f"| `ambiguity_level` | `{json.dumps(report.ambiguity_counts, ensure_ascii=False)}` |",
    ]
    return "\n".join(lines)


def main(dataset_dir: Path | None = None) -> int:
    target = dataset_dir or DEFAULT_DATASET_DIR
    manifest = load_manifest(target)
    examples = load_dataset(target, verify_checksum=True)
    report = run_quality_checks(examples, manifest=manifest)
    gate = "PASS" if report.passed else "FAIL"
    print(
        f"QUALITY_GATE={gate} total_examples={report.total_examples} "
        f"errors={len(report.balance_errors) + len(report.manifest_errors)} "
        f"duplicates={len(report.exact_duplicates) + len(report.near_duplicates)} "
        f"leakage={len(report.leakage_findings)} pii_hits={len(report.pii_findings)} "
        f"max_cross_jaccard={report.max_cross_split_jaccard:.4f} "
        f"max_intra_jaccard={report.max_intra_split_jaccard:.4f}"
    )
    if report.repeated_prefix_warnings:
        print(f"PREFIX_WARNINGS={report.repeated_prefix_warnings}")
    if not report.passed:
        print(report.model_dump_json(indent=2))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
