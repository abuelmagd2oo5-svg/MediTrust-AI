"""Gemini-backed document extraction and bounded app-assistant services."""

from __future__ import annotations

import json
from typing import Literal, TypeVar

from google import genai
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import settings

GEMINI_MODEL = "gemini-2.5-flash"
URGENT_CARE_DISCLAIMER = (
    "This assistant does not provide medical advice or a diagnosis. "
    "For urgent or emergency concerns, contact a qualified healthcare professional "
    "or local emergency services."
)
_SPECIALTIES = (
    "Cardiology",
    "Dermatology",
    "Endocrinology",
    "Family Medicine",
    "Gastroenterology",
    "Gynecology",
    "Neurology",
    "Ophthalmology",
    "Orthopedics",
    "Pediatrics",
    "Psychiatry",
    "Pulmonology",
)

AssistantDestination = Literal[
    "home",
    "appointments",
    "medical_records",
    "emergency_card",
    "profile",
    "none",
]
class IdOcrResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    national_id: str | None = Field(default=None, pattern=r"^[0-9]{14}$")
    full_name: str | None = Field(default=None, max_length=200)
    confidence: float = Field(ge=0, le=1)


class ExtractedDocumentField(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attribute_key: Literal[
        "blood_group", "allergy", "medication_dose", "condition", "other"
    ]
    resource_type: str = Field(min_length=1, max_length=80)
    identity_key: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=5000)
    confidence: float = Field(ge=0, le=1)


class DocumentVlmResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fields: list[ExtractedDocumentField] = Field(max_length=100)


class _AssistantIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent: Literal["navigation", "specialty_suggestion", "unsupported"]
    destination: AssistantDestination = "none"
    specialty: str | None = Field(default=None, max_length=120)

_ModelT = TypeVar("_ModelT", bound=BaseModel)


class GeminiIdOcrAdapter:
    """Extract the Egyptian National ID fields; never returns unvalidated model data."""

    def extract(self, image: bytes, media_type: str) -> IdOcrResult:
        api_key = _api_key()
        if not api_key:
            return IdOcrResult(confidence=0.0)
        if not image:
            raise ValueError("ID image must not be empty")
        text = _generate_content(
            api_key,
            [
                "Read the Egyptian National ID only. Return its 14 ASCII digits, "
                "the printed full name if legible, and a confidence from 0 to 1. "
                "Do not infer missing characters.",
                genai.types.Part.from_bytes(data=image, mime_type=media_type),
            ],
            IdOcrResult,
        )
        return _validated_response(text, IdOcrResult)


class GeminiDocumentVlmAdapter:
    """Extract bounded clinical document facts for human-review workflow."""

    def extract(self, document: bytes, media_type: str) -> DocumentVlmResult:
        api_key = _api_key()
        if not api_key:
            return DocumentVlmResult(fields=[])
        if not document:
            raise ValueError("Medical document must not be empty")
        text = _generate_content(
            api_key,
            [
                "Extract only explicitly printed medical facts. Return each fact's "
                "attribute key, FHIR resource type, stable identity key, verbatim "
                "value, and confidence from 0 to 1. Allowed attribute keys are "
                "blood_group, allergy, medication_dose, condition, and other. "
                "Do not diagnose, infer, normalize uncertain text, or claim clinical "
                "verification. An empty fields list is appropriate when no facts are legible.",
                genai.types.Part.from_bytes(data=document, mime_type=media_type),
            ],
            DocumentVlmResult,
        )
        return _validated_response(text, DocumentVlmResult)


class AssistantService:
    """Suggest app navigation or a specialty, never clinical conclusions."""

    def respond(self, message: str) -> str:
        normalized = message.strip()
        if not normalized:
            raise ValueError("Assistant message must not be blank")
        api_key = _api_key()
        intent = (
            self._gemini_intent(normalized, api_key)
            if api_key
            else self._rule_based_intent(normalized)
        )
        reply = self._render_intent(intent)
        return f"{reply}\n\n{URGENT_CARE_DISCLAIMER}"

    def _gemini_intent(self, message: str, api_key: str) -> _AssistantIntent:
        text = _generate_content(
            api_key,
            (
                "Classify this message only for MediTrust app navigation or an "
                "explicit request to find a medical specialty. Never diagnose, give "
                "treatment, assess urgency, or produce free-form advice. Pick only "
                "the allowed navigation destination and one of the known specialties. "
                "For anything else, use unsupported. Message: " + message[:2000]
            ),
            _AssistantIntent,
        )
        return _validated_response(text, _AssistantIntent)

    @staticmethod
    def _rule_based_intent(message: str) -> _AssistantIntent:
        value = message.casefold()
        destinations: dict[str, AssistantDestination] = {
            "appointment": "appointments",
            "booking": "appointments",
            "record": "medical_records",
            "history": "medical_records",
            "emergency card": "emergency_card",
            "qr": "emergency_card",
            "profile": "profile",
            "home": "home",
        }
        for phrase, destination in destinations.items():
            if phrase in value:
                return _AssistantIntent(intent="navigation", destination=destination)
        for specialty in _SPECIALTIES:
            if specialty.casefold() in value:
                return _AssistantIntent(
                    intent="specialty_suggestion",
                    specialty=specialty,
                )
        return _AssistantIntent(intent="unsupported")

    @staticmethod
    def _render_intent(intent: _AssistantIntent) -> str:
        if intent.intent == "navigation" and intent.destination != "none":
            labels = {
                "home": "Home",
                "appointments": "Appointments",
                "medical_records": "Medical records",
                "emergency_card": "Emergency card",
                "profile": "Profile",
            }
            return f"You can open {labels[intent.destination]} in the MediTrust app."
        if intent.intent == "specialty_suggestion":
            selected = next(
                (
                    specialty
                    for specialty in _SPECIALTIES
                    if specialty.casefold() == (intent.specialty or "").casefold()
                ),
                None,
            )
            if selected is not None:
                return f"You can search for a {selected} physician in MediTrust."
        return (
            "I can help you navigate MediTrust or find a medical specialty. "
            "Please choose Appointments, Medical records, Emergency card, or Profile."
        )


def _api_key() -> str:
    secret = settings.gemini_api_key
    return secret.get_secret_value().strip() if secret is not None else ""


def _generate_content(
    api_key: str,
    contents: str | list[str | genai.types.Part],
    response_schema: type[BaseModel],
) -> str | None:
    client = genai.Client(api_key=api_key)
    try:
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=contents,
            config={
                "response_mime_type": "application/json",
                "response_schema": response_schema,
            },
        )
        return response.text
    finally:
        client.close()


def _validated_response(text: str | None, model: type[_ModelT]) -> _ModelT:
    if not text:
        raise ValueError("Gemini returned an empty structured response")
    try:
        return model.model_validate(json.loads(text))
    except (json.JSONDecodeError, ValidationError) as error:
        raise ValueError("Gemini returned an invalid structured response") from error
