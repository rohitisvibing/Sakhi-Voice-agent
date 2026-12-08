"""Approval workflow: create requests, resolve them, and translate decisions into directives."""

from dataclasses import dataclass

from app.models.common import utcnow
from app.models.conversation import Approval, ApprovalDecision, ApprovalStatus
from app.models.engine import ApprovalNeed, TurnPlan
from app.models.mission import ApprovalKind
from app.providers.languages import guess_code, to_code

HOLDING_LINES = {
    "Kannada": "ಒಂದು ನಿಮಿಷ, ನಾನು ಇದನ್ನು ಖಚಿತಪಡಿಸಿಕೊಳ್ಳುತ್ತೇನೆ.",
    "Hindi": "एक मिनट, मैं इसकी पुष्टि कर लेती हूँ।",
    "Tamil": "ஒரு நிமிடம், நான் இதை உறுதி செய்கிறேன்.",
    "Telugu": "ఒక్క నిమిషం, నేను దీన్ని నిర్ధారించుకుంటాను.",
    "Odia": "ଗୋଟିଏ ମିନିଟ୍, ମୁଁ ଏହା ନିଶ୍ଚିତ କରିନେଉଛି।",
    "Malayalam": "ഒരു നിമിഷം, ഞാൻ ഇത് ഉറപ്പാക്കട്ടെ.",
    "Marathi": "एक मिनिट, मी याची खात्री करून घेते.",
    "Bengali": "এক মিনিট, আমি এটা নিশ্চিত করে নিচ্ছি।",
    "Gujarati": "એક મિનિટ, હું આની ખાતરી કરી લઉં.",
    "Punjabi": "ਇੱਕ ਮਿੰਟ, ਮੈਂ ਇਸਦੀ ਪੁਸ਼ਟੀ ਕਰ ਲਵਾਂ।",
    "English": "One moment please, let me confirm that.",
}


def in_language(text: str, language: str) -> bool:
    """Whether `text` is written in `language`'s script (English: no Indic script at all)."""
    code = guess_code(text)
    want = to_code(language, "")
    if language == "English":
        return code is None
    return code is not None and (code == want or {code, want} <= {"hi-IN", "mr-IN"})


def holding_line(plan: TurnPlan, language: str | None = None) -> str:
    """What she says while you decide: in the conversation's language, whatever the model
    wrote."""
    lang = language or plan.response_language
    if plan.holding_line and in_language(plan.holding_line, lang):
        return plan.holding_line
    return HOLDING_LINES.get(lang, HOLDING_LINES.get(plan.response_language,
                                                     HOLDING_LINES["English"]))


def create(conversation_id: str, need: ApprovalNeed, disclosure_key: str | None) -> Approval:
    return Approval(conversation_id=conversation_id, kind=need.kind, request=need.request,
                    proposed=need.proposed, reason=need.reason, disclosure_key=disclosure_key,
                    request_en=need.request_en, proposed_en=need.proposed_en)


@dataclass
class Resolution:
    """What the session should do next after the principal decides."""

    speak_proposed: bool = False          # say the held response verbatim
    directive: str | None = None          # or plan a fresh turn with this directive
    instruction: str | None = None        # a new principal instruction to record
    disclose_key: str | None = None       # one-turn disclosure
    authorise_amounts: bool = False       # amounts in the held plan become authorised
    commitment: str | None = None         # a commitment to record in state


def resolve(approval: Approval, decision: ApprovalDecision, plan: TurnPlan | None) -> Resolution:
    approval.status = decision.decision
    approval.alternative_text = decision.alternative_text
    approval.resolved_at = utcnow()
    if decision.decision == ApprovalStatus.approved:
        if approval.kind == ApprovalKind.info_disclosure:
            return Resolution(disclose_key=approval.disclosure_key,
                              directive="The principal approved sharing the requested "
                                        "information. Answer the counterparty's question now.")
        res = Resolution(speak_proposed=plan is not None, authorise_amounts=True)
        if approval.kind in (ApprovalKind.final_commitment, ApprovalKind.financial):
            res.commitment = (plan.accepted_terms if plan and plan.accepted_terms
                              else approval.proposed)
        if plan is None:
            res.directive = f"The principal approved: {approval.proposed}. Proceed with it."
        return res
    if decision.decision == ApprovalStatus.rejected:
        return Resolution(directive=(
            f"The principal REJECTED this: \"{approval.proposed}\". Do not do it or imply it. "
            "Politely continue toward the objective within your limits."))
    alt = (decision.alternative_text or "").strip()
    return Resolution(instruction=alt, directive=(
        f"The principal wants you to respond this way instead: \"{alt}\". Say that now, "
        "in the conversation's language."))
