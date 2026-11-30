"""Tests for the fixed confidence gate and clinical review-state invariants."""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import UniqueConstraint

from app.auth_and_audit import require_roles
from app.clinical_ocr import (
    CRITICAL_ATTRIBUTES,
    CONFIDENCE_THRESHOLD,
    MedicalFieldExtractionRequest,
    NationalIdExtractionRequest,
    classify_extraction_state,
    router,
)
from app.models.clinical import FhirResource, VerificationState
from app.models.identity import UserRole


def test_fixed_confidence_boundary_for_noncritical_fields() -> None:
    assert CONFIDENCE_THRESHOLD == 0.99
    assert classify_extraction_state(0.99, critical_attribute=False) is VerificationState.S_VER
    assert classify_extraction_state(0.9899, critical_attribute=False) is VerificationState.S_PEND
    assert classify_extraction_state(0.0, critical_attribute=False) is VerificationState.S_PEND


@pytest.mark.parametrize("attribute", sorted(CRITICAL_ATTRIBUTES))
def test_critical_attributes_never_auto_verify(attribute: str) -> None:
    assert classify_extraction_state(1.0, critical_attribute=True) is VerificationState.S_PEND
    assert classify_extraction_state(0.99, critical_attribute=True) is VerificationState.S_PEND


def test_conflicts_always_enter_conflict_state_even_for_critical_facts() -> None:
    assert (
        classify_extraction_state(
            1.0,
            critical_attribute=True,
            has_conflict=True,
        )
        is VerificationState.S_CONF
    )


@pytest.mark.parametrize("confidence", [-0.01, 1.01])
def test_invalid_confidence_is_rejected(confidence: float) -> None:
    with pytest.raises(ValueError, match="between 0 and 1"):
        classify_extraction_state(confidence, critical_attribute=False)


def test_national_id_input_requires_exactly_14_ascii_digits() -> None:
    with pytest.raises(ValidationError):
        NationalIdExtractionRequest(
            patient_id=uuid.uuid4(),
            national_id="1234567890123",
            document_ref="private://id-document",
            confidence=0.99,
        )
    with pytest.raises(ValidationError):
        NationalIdExtractionRequest(
            patient_id=uuid.uuid4(),
            national_id="١٢٣٤٥٦٧٨٩٠١٢٣٤",
            document_ref="private://id-document",
            confidence=0.99,
        )


def test_medical_field_boundary_validates_confidence_and_value_limits() -> None:
    payload = MedicalFieldExtractionRequest(
        patient_id=uuid.uuid4(),
        resource_type="Observation",
        identity_key="blood",
        attribute_key="blood_group",
        value="O+",
        confidence=0.999,
        document_ref="doc:123",
    )
    assert payload.identity_key == "blood"
    assert payload.attribute_key == "blood_group"
    with pytest.raises(ValidationError):
        MedicalFieldExtractionRequest(
            patient_id=uuid.uuid4(),
            resource_type="Observation",
            identity_key="allergy",
            attribute_key="other",
            value="x",
            confidence=1.1,
            document_ref="doc:123",
        )


def test_clinical_model_enforces_resource_jsonb_and_review_states() -> None:
    assert FhirResource.__table__.c.resource.type.__class__.__name__ == "JSONB"
    assert {item.value for item in VerificationState} == {"S_VER", "S_PEND", "S_CONF"}
    appointment_unique_constraints = [
        constraint
        for constraint in FhirResource.__table__.constraints
        if isinstance(constraint, UniqueConstraint)
    ]
    assert appointment_unique_constraints == []


def test_patient_cannot_use_physician_review_dependency() -> None:
    physician_only = require_roles(UserRole.PHYSICIAN)
    with pytest.raises(HTTPException) as error:
        physician_only(type("Actor", (), {"role": UserRole.PATIENT})())
    assert error.value.status_code == 403
    assert error.value.detail == "forbidden_role"


def test_public_api_does_not_accept_client_supplied_ocr_scores() -> None:
    paths = {route.path for route in router.routes}
    assert "/api/clinical/id-checks" not in paths
    assert "/api/clinical/medical-fields" not in paths
    assert "/api/clinical/resources/{resource_id}/review" in paths
