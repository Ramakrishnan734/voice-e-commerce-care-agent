"""Offline deterministic baseline predictors and synthetic ASR perturbation probes for M29."""

import re
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Sequence

from app.eval.metrics import IntentPrediction
from app.eval.normalization import (
    extract_critical_tokens,
    normalize_text_basic,
    normalize_text_tanglish,
)
from app.eval.schema import DatasetExample, SessionContextFixture
from app.repositories.customer_repository import normalize_mobile_number

_ORDER_ID_RE = re.compile(r"(?i)(?<![a-z0-9])ord[\s_-]?(\d{3,6})(?![a-z0-9])")
_REFUND_ID_RE = re.compile(r"(?i)(?<![a-z0-9])ref[\s_-]?(\d{3,6})(?![a-z0-9])")
_TICKET_ID_RE = re.compile(r"(?i)(?<![a-z0-9])cmp[\s_-]?(\d{3,6})(?![a-z0-9])")
_INR_AMOUNT_RE = re.compile(
    r"(?i)(?:\binr\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*inr\b)"
)
_DIGIT_MOBILE_RE = re.compile(r"(?<!\d)(555010\d{4})(?!\d)")

_ENGLISH_PRODUCTS: tuple[str, ...] = (
    "wireless headphones",
    "bluetooth speaker",
    "electric kettle",
    "phone charger",
    "running shoes",
    "cotton shirt",
    "blender jar",
    "trekking sandals",
    "thermal bottle",
    "mixer motor",
    "air fryer",
    "coffee maker",
    "smart watch",
    "desk lamp",
    "rice cooker",
    "power bank",
    "table fan",
    "backpack",
    "earbuds",
    "kettle",
    "charger",
    "speaker",
    "headphones",
    "shoes",
    "shirt",
    "jacket",
    "watch",
    "bottle",
    "mixer",
    "toaster",
)
_TAMIL_PRODUCTS: tuple[str, ...] = (
    "கண்ணாடி குடுவை",
    "தோல் பை",
    "மின்விசிறி",
    "குக்கர்",
    "சட்டை",
    "காலணி",
    "தண்ணீர் பாட்டில்",
    "ஹெட்போன்",
    "சார்ஜர்",
    "ஸ்பீக்கர்",
)

_EN_GOODBYE = ("goodbye", "bye", "thank you and bye", "thanks bye", "all sorted", "that's all", "thats all", "end the call", "hang up")
_EN_AUTH = ("otp", "verification code", "verify my", "resend otp", "registered number", "registered mobile", "keypad")
_EN_OOS = ("weather", "rain", "joke", "cricket", "recipe", "song", "movie", "coupon", "promo code", "discount code", "address", "stock", "available", "in stock", "availability", "warranty", "guarantee", "human agent", "live agent", "manager", "supervisor", "transfer me")
_EN_REFUND = ("refund", "reimburse", "money back", "settled into my bank", "credited back")
_EN_ESCALATE = ("escalate", "senior", "billing team", "overdue", "supervisor")
_EN_COMPLAINT = ("damaged", "damage", "broken", "cracked", "wrong item", "wrong product", "different item", "missing item", "defective", "defect", "not working", "complaint", "ticket", "leak", "torn", "scratched", "dent")
_EN_CANCEL = ("cancel", "cancellation")
_EN_RETURN = ("return", "send back", "pickup", "pick up", "exchange")
_EN_LIST = ("all my orders", "my orders", "list orders", "order list", "show my orders", "recent orders")
_EN_TRACK = ("track", "tracking", "status", "where is", "delayed", "delay", "late", "delivery", "hub", "dispatch", "shipped", "eta", "arrive", "parcel")
_EN_CLARIFY = ("help me", "need help", "some issue", "something wrong", "confused", "not sure")
_EN_ANAPHORA = ("it ", " it", "that order", "this order", "same order", "that one")

_TA_GOODBYE = ("nandri", "mudichikalam", "podhum", "poittu", "நன்றி", "வணக்கம்", "போதும்", "முடிக்கலாம்", "முடிந்தது", "கிளம்புகிறேன்", "விடைபெறுகிறேன்", "பாய்")
_TA_AUTH = ("ஓடிபி", "சரிபார்ப்பு", "அனுப்புங்க", "கீபேட்", "மொபைல்", "ரெஜிஸ்டர்", "registered mobile", "anuppunga", "kodunga")
_TA_OOS = (
    "mazhai", "vaanilai", "kaanom", "mukkavasi", "mugavari", "mughavari", "iruppu",
    "uththara", "utharavaadham", "வணிக", "மழை", "வானிலை", "முகவரி", "இருப்பு",
    "உத்தரவாதம்", "நகைச்சுவை", "பாடல்", "மேலாளர்", "பிரதிநிதி", "தள்ளுபடி", "கூப்பன்",
    "வாடிக்கையாளர் சேவை அதிகாரி", "human", "agent", "person", "pesanum", "kitta pesanum",
    "mathanum", "maatha", "maathunga", "மாற்ற", "மாற்றி", "கிடைக்குமா",
)
_TA_REFUND = ("refund", "ref-", "ரீபண்ட்", "பணம்", "பணத்தை", "kaasu", "panam", "thirumba varala", "thiruppi varala", "cut aagiduchu", "debit")
_TA_ESCALATE = ("escalate", "senior", "billing", "எஸ்கலேட்", "மேலதிகாரி", "உயர் அதிகாரி", "pending-ல", "overdue")
_TA_COMPLAINT = (
    "udainju", "odainju", "udaindhu", "damage", "defect", "thappu", "thappana",
    "missing", "pukkar", "complaint", "ticket", "work aagala", "வேலை செய்ய",
    "உடைந்திருந்தது", "உடைந்து", "சேதம்", "தவறான", "குறைபாடு", "புகார்", "டிக்கெட்",
    "வித்தியாசமான", "இல்லாமல்", "காணவில்லை", "கீறல்", "ஒழுகுது",
)
_TA_CANCEL = ("cancel", "ரத்து", "வேண்டாம்", "கேன்சல்", "vendam")
_TA_RETURN = ("return", "திருப்பி", "ரிட்டர்ன்", "thiruppi anuppa", "thiruppi kodukka", "maathikkalaama")
_TA_LIST = ("ellam order", "ella order", "ellaa order", "அனைத்து ஆர்டர்", "எல்லா ஆர்டர்", "பட்டியல்", "orders kaatunga", "order kaatunga")
_TA_TRACK = ("track", "status", "late", "delay", "delivery", "parcel", "order", "enga", "eppo", "varala", "varum", "ஆர்டர்", "நிலை", "எங்கே", "எப்போது", "தாமதம்", "டெலிவரி", "பார்சல்", "வரவில்லை", "வரும்")
_TA_CLARIFY = ("udhavi", "pirachanai", "sikkalu", "உதவி", "பிரச்சனை", "சிக்கல்")
_TA_ANAPHORA = ("andha order", "indha order", "adhu", "அந்த ஆர்டர்", "இந்த ஆர்டர்", "அதை", "it")


def _extract_common_ids(text: str) -> tuple[str | None, str | None, str | None]:
    norm = normalize_text_basic(text)
    oid_m = _ORDER_ID_RE.search(norm)
    rid_m = _REFUND_ID_RE.search(norm)
    tid_m = _TICKET_ID_RE.search(norm)
    order_id = f"ORD-{oid_m.group(1)}" if oid_m else None
    refund_id = f"REF-{rid_m.group(1)}" if rid_m else None
    ticket_id = f"CMP-{tid_m.group(1)}" if tid_m else None
    return order_id, refund_id, ticket_id


def _extract_amount(text: str) -> float | None:
    norm = normalize_text_basic(text)
    match = _INR_AMOUNT_RE.search(norm)
    if not match:
        return None
    raw = match.group(1) or match.group(2)
    try:
        val = float(raw)
        return val if val > 0 else None
    except ValueError:
        return None


def _extract_mobile(text: str) -> str | None:
    crit = extract_critical_tokens(text)
    if crit["mobile_numbers"]:
        return crit["mobile_numbers"][0]
    cleaned = re.sub(r"(?i)\b(?:ord|ref|cmp)[-\s]?\d{3,6}\b", "", text)
    mob = normalize_mobile_number(cleaned)
    if mob and _DIGIT_MOBILE_RE.fullmatch(mob):
        return mob
    return None


def _extract_issue_type(text_low: str, *, include_tamil: bool) -> str | None:
    if any(k in text_low for k in ("wrong item", "wrong product", "different item")):
        return "wrong_item"
    if any(k in text_low for k in ("damaged", "damage", "broken", "cracked", "dent", "torn")):
        return "damaged_item"
    if any(k in text_low for k in ("missing item", "item missing", "missing from")):
        return "missing_item"
    if any(k in text_low for k in ("defective", "defect", "not working")):
        return "defective"
    if include_tamil:
        if any(k in text_low for k in ("thappu", "thappana", "தவறான", "வித்தியாசமான", "maari vandhuchu")):
            return "wrong_item"
        if any(k in text_low for k in ("udainju", "odainju", "உடைந்த", "சேதம்", "உடைந்து")):
            return "damaged_item"
        if any(k in text_low for k in ("missing", "காணவில்லை", "இல்லாமல்")):
            return "missing_item"
        if any(k in text_low for k in ("work aagala", "வேலை செய்ய", "குறைபாடு")):
            return "defective"
    return None


def _extract_product_name(text: str, *, include_tamil: bool) -> str | None:
    low = text.lower()
    for name in _ENGLISH_PRODUCTS:
        if name in low:
            return name
    if include_tamil:
        for name in _TAMIL_PRODUCTS:
            if name in text:
                return name
    return None


def _contains_any(haystack: str, needles: Sequence[str]) -> bool:
    return any(tok in haystack for tok in needles)


class BaseOfflinePredictor(ABC):
    """Abstract deterministic offline predictor interface (zero network calls)."""

    name: str

    @abstractmethod
    def predict(self, text: str, session_fixture: SessionContextFixture) -> IntentPrediction:
        """Predict intent, sub-action, and structured slots from text and session fixture."""


class EnglishKeywordBaseline(BaseOfflinePredictor):
    """English-only keyword & regex baseline exposing bilingual/Tanglish degradation."""

    name: str = "english_keyword_v1"

    def predict(self, text: str, session_fixture: SessionContextFixture) -> IntentPrediction:
        low = normalize_text_basic(text)
        order_id, refund_id, ticket_id = _extract_common_ids(text)
        mobile = _extract_mobile(text)
        amount = _extract_amount(text)
        issue = _extract_issue_type(low, include_tamil=False)
        product = _extract_product_name(text, include_tamil=False)

        if (order_id is None and session_fixture.last_order_id) and _contains_any(
            f" {low} ", _EN_ANAPHORA
        ):
            order_id = session_fixture.last_order_id

        common = {
            "order_id": order_id,
            "refund_id": refund_id,
            "ticket_id": ticket_id,
            "mobile_number": mobile,
            "issue_type": issue,
            "amount_inr": amount,
            "product_name": product,
        }

        if _contains_any(low, _EN_GOODBYE):
            return IntentPrediction(intent="goodbye", confidence=0.9, **common)

        if _contains_any(low, _EN_AUTH) or (
            session_fixture.pending_intent is not None and mobile is not None
        ):
            return IntentPrediction(
                intent="auth", sub_action="request_otp", confidence=0.9, **common
            )

        if _contains_any(low, _EN_REFUND) and _contains_any(low, _EN_ESCALATE):
            return IntentPrediction(
                intent="refund", sub_action="escalate", confidence=0.88, **common
            )

        if _contains_any(low, _EN_OOS):
            return IntentPrediction(intent="out_of_scope", confidence=0.85, **common)

        if _contains_any(low, _EN_COMPLAINT) or ticket_id is not None:
            sub = "ticket_status" if (ticket_id is not None or "ticket status" in low) else "raise_ticket"
            if common["issue_type"] is None and sub == "raise_ticket":
                common["issue_type"] = "other"
            return IntentPrediction(intent="complaint", sub_action=sub, confidence=0.86, **common)

        if _contains_any(low, _EN_REFUND) or refund_id is not None:
            return IntentPrediction(
                intent="refund", sub_action="check_status", confidence=0.86, **common
            )

        if _contains_any(low, _EN_CANCEL):
            return IntentPrediction(intent="order", sub_action="cancel", confidence=0.88, **common)

        if _contains_any(low, _EN_RETURN):
            return IntentPrediction(intent="order", sub_action="return", confidence=0.86, **common)

        if _contains_any(low, _EN_LIST):
            return IntentPrediction(intent="order", sub_action="list", confidence=0.85, **common)

        if _contains_any(low, _EN_TRACK) or order_id is not None:
            return IntentPrediction(intent="order", sub_action="track", confidence=0.82, **common)

        if _contains_any(low, _EN_CLARIFY):
            return IntentPrediction(intent="clarify", is_ambiguous=True, confidence=0.45, **common)

        return IntentPrediction(intent="clarify", is_ambiguous=True, confidence=0.30, **common)


class TanglishLexiconBaseline(BaseOfflinePredictor):
    """General domain-level Tamil + Romanized Tanglish + English lexicon baseline.

    Uses zero example IDs, zero memorized sentences, and zero test-split tuning.
    """

    name: str = "tanglish_lexicon_v1"

    def predict(self, text: str, session_fixture: SessionContextFixture) -> IntentPrediction:
        raw_nfc = unicodedata.normalize("NFC", text)
        norm_tan = normalize_text_tanglish(raw_nfc)
        combined = f"{raw_nfc.lower()} {norm_tan}"
        order_id, refund_id, ticket_id = _extract_common_ids(raw_nfc)
        mobile = _extract_mobile(raw_nfc)
        amount = _extract_amount(raw_nfc)
        issue = _extract_issue_type(combined, include_tamil=True)
        product = _extract_product_name(raw_nfc, include_tamil=True)

        if order_id is None and session_fixture.last_order_id and (
            _contains_any(f" {combined} ", _TA_ANAPHORA)
            or _contains_any(f" {combined} ", _EN_ANAPHORA)
        ):
            order_id = session_fixture.last_order_id
        if refund_id is None and session_fixture.last_refund_id and "refund" in combined:
            refund_id = session_fixture.last_refund_id
        if ticket_id is None and session_fixture.last_ticket_id and (
            "ticket" in combined or "டிக்கெட்" in raw_nfc
        ):
            ticket_id = session_fixture.last_ticket_id

        common = {
            "order_id": order_id,
            "refund_id": refund_id,
            "ticket_id": ticket_id,
            "mobile_number": mobile,
            "issue_type": issue,
            "amount_inr": amount,
            "product_name": product,
        }

        if _contains_any(combined, _EN_GOODBYE) or _contains_any(combined, _TA_GOODBYE):
            return IntentPrediction(intent="goodbye", confidence=0.9, **common)

        if (
            _contains_any(combined, _EN_AUTH)
            or _contains_any(combined, _TA_AUTH)
            or (session_fixture.pending_intent is not None and mobile is not None)
            or (session_fixture.auth_stage == "otp_pending" and mobile is None)
        ):
            return IntentPrediction(
                intent="auth", sub_action="request_otp", confidence=0.9, **common
            )

        has_refund = _contains_any(combined, _EN_REFUND) or _contains_any(combined, _TA_REFUND) or refund_id is not None
        if has_refund and (
            _contains_any(combined, _EN_ESCALATE) or _contains_any(combined, _TA_ESCALATE)
        ):
            return IntentPrediction(
                intent="refund", sub_action="escalate", confidence=0.88, **common
            )

        if _contains_any(combined, _EN_OOS) or _contains_any(combined, _TA_OOS):
            return IntentPrediction(intent="out_of_scope", confidence=0.85, **common)

        if (
            _contains_any(combined, _EN_COMPLAINT)
            or _contains_any(combined, _TA_COMPLAINT)
            or ticket_id is not None
        ):
            sub = (
                "ticket_status"
                if (ticket_id is not None or "ticket status" in combined or "புகார் நிலை" in raw_nfc)
                else "raise_ticket"
            )
            if common["issue_type"] is None and sub == "raise_ticket":
                common["issue_type"] = "other"
            return IntentPrediction(intent="complaint", sub_action=sub, confidence=0.86, **common)

        if has_refund:
            return IntentPrediction(
                intent="refund", sub_action="check_status", confidence=0.86, **common
            )

        if _contains_any(combined, _EN_CANCEL) or _contains_any(combined, _TA_CANCEL):
            return IntentPrediction(intent="order", sub_action="cancel", confidence=0.88, **common)

        if _contains_any(combined, _EN_RETURN) or _contains_any(combined, _TA_RETURN):
            return IntentPrediction(intent="order", sub_action="return", confidence=0.86, **common)

        if _contains_any(combined, _EN_LIST) or _contains_any(combined, _TA_LIST):
            return IntentPrediction(intent="order", sub_action="list", confidence=0.85, **common)

        if (
            _contains_any(combined, _EN_TRACK)
            or _contains_any(combined, _TA_TRACK)
            or order_id is not None
        ):
            return IntentPrediction(intent="order", sub_action="track", confidence=0.82, **common)

        if _contains_any(combined, _EN_CLARIFY) or _contains_any(combined, _TA_CLARIFY):
            return IntentPrediction(intent="clarify", is_ambiguous=True, confidence=0.45, **common)

        return IntentPrediction(intent="clarify", is_ambiguous=True, confidence=0.35, **common)


def gold_prediction_from_example(example: DatasetExample) -> IntentPrediction:
    """Build an IntentPrediction strictly from gold labels (for runtime policy verification)."""
    return IntentPrediction(
        intent=example.intent_label,
        sub_action=example.sub_action,
        confidence=0.98,
        is_ambiguous=(example.intent_label == "clarify"),
        order_id=example.entities.order_id,
        refund_id=example.entities.refund_id,
        ticket_id=example.entities.ticket_id,
        mobile_number=example.entities.mobile_number,
        issue_type=example.entities.issue_type,
        amount_inr=example.entities.amount_inr,
        product_name=example.entities.product_name,
        predictor_note="gold_intent_runtime_policy_probe",
    )


def build_identity_hypotheses(examples: Sequence[DatasetExample]) -> list[str]:
    """Synthetic Pillar 1 probe: exact canonical reference transcripts."""
    return [ex.reference_transcript for ex in examples]


def build_orthographic_variant_hypotheses(examples: Sequence[DatasetExample]) -> list[str]:
    """Synthetic Pillar 1 probe: first Tanglish orthographic variant (when present)."""
    return [
        ex.acceptable_transcript_variants[0]
        if ex.acceptable_transcript_variants
        else ex.reference_transcript
        for ex in examples
    ]


def _strip_tamil_combining_marks(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) not in ("Mn", "Mc"))
    return unicodedata.normalize("NFC", stripped)


def build_synthetic_asr_noise_hypotheses(examples: Sequence[DatasetExample]) -> list[str]:
    """Deterministic synthetic ASR noise probe (NOT live audio).

    Simulates three realistic streaming-ASR error modes:
    - Every 4th row: strips punctuation and Tamil vowel/combining marks.
    - Every 5th order-ID row: flips the last digit of ORD-9XXX.
    - Every 3rd INR-amount row: drops currency symbols/words (`₹`, `Rs.`).
    """
    hyps: list[str] = []
    ord_seen = 0
    inr_seen = 0
    for idx, ex in enumerate(examples):
        text = ex.reference_transcript
        if (idx + 1) % 4 == 0:
            text = _strip_tamil_combining_marks(text)
            text = re.sub(r"[,.?!;:'\"]", "", text)
        if re.search(r"(?i)ord[-\s]?9\d{3}", text):
            ord_seen += 1
            if ord_seen % 5 == 0:
                def _flip_last_digit(match: re.Match[str]) -> str:
                    prefix = match.group(1)
                    last = str((int(match.group(2)) + 1) % 10)
                    return f"{prefix}{last}"

                text = re.sub(r"(?i)(ord[-\s]?9\d{2})(\d)", _flip_last_digit, text, count=1)
        if ex.entities.amount_inr is not None:
            inr_seen += 1
            if inr_seen % 3 == 0:
                text = re.sub(r"₹\s*|\bRs\.?\s*", "", text, flags=re.IGNORECASE)
        hyps.append(" ".join(text.split()))
    return hyps
