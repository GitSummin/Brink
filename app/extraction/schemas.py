"""Financial object schemas (§2 of the plan).

`span_ids` must be non-empty unless `value_status == "unknown"` — enforced
here as a pydantic validator so it's a code-level guarantee, not a reporting
convention. Every object also always carries an `ambiguity` verdict: the
extractor must explicitly say `is_ambiguous: false` rather than silently
omitting a second reading (strict JSON-schema tool use makes the field
mandatory — see extraction/extractor.py).
"""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, Field, model_validator

ValueStatus = Literal["disclosed", "derived", "unknown"]


class AmbiguityBranch(BaseModel):
    branch_id: str
    description: str
    resolved_value: float | str | None = None
    probability_prior: float | None = None


class Ambiguity(BaseModel):
    is_ambiguous: bool
    branches: list[AmbiguityBranch] = Field(default_factory=list)


class CreditFacilityExtraction(BaseModel):
    """What extract_objects must return for object_type='credit_facility'."""

    facility_name: str
    committed_amount: float | None = None
    drawn_amount: float | None = None
    available_amount: float | None = None
    maturity_date: str | None = None
    currency: str
    value_status: ValueStatus
    confidence: float
    ambiguity: Ambiguity


class CreditFacilityCandidate(BaseModel):
    """One distinct credit facility mentioned in a filing excerpt — used only
    to ENUMERATE what exists (generic new-issuer path, graph.py's
    `discover_facilities`), never to extract amounts. Amount extraction still
    goes through the existing single-facility `CreditFacilityExtraction`
    during `investigate()`, once this facility is selected for investigation
    — keeps the "LLM enumerates, LLM extracts one at a time under code
    control" split the project already uses elsewhere (e.g. sweep_debt_like)."""

    facility_name: str
    facility_type: Literal[
        "revolving", "term_loan", "delayed_draw_term_loan", "letter_of_credit",
        "commercial_paper_backup", "accounts_receivable_securitization", "other",
    ]
    currency: str
    distinct_keywords: list[str] = Field(
        default_factory=list,
        description="1-3 short substrings that distinguish this facility's name from any OTHER facility "
        "mentioned in the same excerpt (e.g. ['Revolving', 'Revolver'] vs ['Term Loan', 'Delayed Draw']) — "
        "used later to reject an extraction that actually matches a different facility.",
    )


class CreditFacilityDiscovery(BaseModel):
    """What discover_credit_facilities must return — zero or more distinct
    facilities found in the excerpt. Zero is a valid, honest answer (the
    issuer may simply have no committed credit facility disclosed)."""

    facilities: list[CreditFacilityCandidate] = Field(default_factory=list)


class QuasiDebtExtraction(BaseModel):
    """What sweep_debt_like must return for a candidate quasi-debt arrangement
    (starting with supply-chain/supplier finance programs, ASU 2022-04).
    `balance_sheet_classification`/`due_within_12_months`/`overlaps_with_reported_debt`
    are explicit LLM judgments used to decide inclusion — never inferred
    silently by the orchestration layer."""

    program_name: str
    outstanding_balance: float | None = None
    currency: str
    balance_sheet_classification: Literal["accounts_payable", "long_term_debt", "short_term_debt", "unclear"]
    due_within_12_months: bool
    overlaps_with_reported_debt: bool
    value_status: ValueStatus
    confidence: float
    ambiguity: Ambiguity


class FinancialObject(BaseModel):
    object_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    object_type: Literal[
        "debt_instrument",
        "credit_facility",
        "cash_equivalent",
        "maturity_bucket",
        "lease_liability",
        "quasi_debt",
        "guarantee",
    ]
    issuer_id: str
    as_of: str  # ISO date
    fields: dict
    currency: str
    period: str | None = None
    value_status: ValueStatus
    confidence: float | None = None
    span_ids: list[str] = Field(default_factory=list)
    interpretation_branches: list[AmbiguityBranch] = Field(default_factory=list)
    extracted_by: str
    cross_check_status: Literal["agree", "disagree", "not_run"] = "not_run"

    @model_validator(mode="after")
    def _provenance_or_unknown(self) -> "FinancialObject":
        if self.value_status != "unknown" and not self.span_ids:
            raise ValueError(
                f"FinancialObject({self.object_type}) has value_status="
                f"'{self.value_status}' but no span_ids — every disclosed/derived "
                "value must trace to evidence, or be marked 'unknown'."
            )
        return self


CREDIT_FACILITY_TOOL_SCHEMA = {
    "name": "extract_credit_facility",
    "description": "Extract a credit facility's committed/drawn/available amounts from a filing excerpt.",
    "input_schema": {
        "type": "object",
        "properties": {
            "facility_name": {"type": "string"},
            "committed_amount": {"type": ["number", "null"], "description": "In the filing's reporting currency, same scale as the excerpt (e.g. millions)."},
            "drawn_amount": {"type": ["number", "null"]},
            "available_amount": {"type": ["number", "null"]},
            "maturity_date": {"type": ["string", "null"], "description": "ISO date, or null if not stated in this excerpt."},
            "currency": {"type": "string"},
            "value_status": {"type": "string", "enum": ["disclosed", "derived", "unknown"]},
            "confidence": {"type": "number"},
            "ambiguity": {
                "type": "object",
                "properties": {
                    "is_ambiguous": {"type": "boolean"},
                    "branches": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "branch_id": {"type": "string"},
                                "description": {"type": "string"},
                                "resolved_value": {"type": ["number", "string", "null"]},
                                "probability_prior": {"type": ["number", "null"]},
                            },
                            "required": ["branch_id", "description"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["is_ambiguous", "branches"],
                "additionalProperties": False,
            },
        },
        "required": [
            "facility_name",
            "committed_amount",
            "drawn_amount",
            "available_amount",
            "maturity_date",
            "currency",
            "value_status",
            "confidence",
            "ambiguity",
        ],
        "additionalProperties": False,
    },
}

CREDIT_FACILITY_DISCOVERY_TOOL_SCHEMA = {
    "name": "discover_credit_facilities",
    "description": "Enumerate every DISTINCT committed credit facility (revolving, term loan, delayed draw, "
    "letter of credit, commercial paper backup, AR securitization, etc.) mentioned in a filing excerpt — "
    "names and types only, no amounts. Return an empty list if the excerpt discloses no such facility.",
    "input_schema": {
        "type": "object",
        "properties": {
            "facilities": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "facility_name": {"type": "string"},
                        "facility_type": {
                            "type": "string",
                            "enum": [
                                "revolving", "term_loan", "delayed_draw_term_loan", "letter_of_credit",
                                "commercial_paper_backup", "accounts_receivable_securitization", "other",
                            ],
                        },
                        "currency": {"type": "string"},
                        "distinct_keywords": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["facility_name", "facility_type", "currency", "distinct_keywords"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["facilities"],
        "additionalProperties": False,
    },
}

QUASI_DEBT_TOOL_SCHEMA = {
    "name": "extract_quasi_debt",
    "description": "Extract a candidate quasi-debt arrangement's outstanding balance and classification "
    "from a filing excerpt (e.g. a supplier/supply-chain finance program note, ASU 2022-04). Judge, from "
    "the excerpt alone, whether it is due within 12 months and whether it could overlap with the issuer's "
    "already-reported debt maturities — do not guess beyond what the excerpt states.",
    "input_schema": {
        "type": "object",
        "properties": {
            "program_name": {"type": "string"},
            "outstanding_balance": {"type": ["number", "null"], "description": "In the filing's reporting currency/scale (e.g. millions)."},
            "currency": {"type": "string"},
            "balance_sheet_classification": {
                "type": "string", "enum": ["accounts_payable", "long_term_debt", "short_term_debt", "unclear"],
            },
            "due_within_12_months": {"type": "boolean"},
            "overlaps_with_reported_debt": {
                "type": "boolean",
                "description": "True only if the excerpt itself indicates this balance is already counted within reported debt maturities.",
            },
            "value_status": {"type": "string", "enum": ["disclosed", "derived", "unknown"]},
            "confidence": {"type": "number"},
            "ambiguity": {
                "type": "object",
                "properties": {
                    "is_ambiguous": {"type": "boolean"},
                    "branches": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "branch_id": {"type": "string"},
                                "description": {"type": "string"},
                                "resolved_value": {"type": ["number", "string", "null"]},
                                "probability_prior": {"type": ["number", "null"]},
                            },
                            "required": ["branch_id", "description"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["is_ambiguous", "branches"],
                "additionalProperties": False,
            },
        },
        "required": [
            "program_name", "outstanding_balance", "currency", "balance_sheet_classification",
            "due_within_12_months", "overlaps_with_reported_debt", "value_status", "confidence", "ambiguity",
        ],
        "additionalProperties": False,
    },
}


class CrossCheckResult(BaseModel):
    """고도화 3단계 — 이미 추출된 후보 수치를 독립적으로 반증 시도한
    결과(app/extraction/cross_check.py의 verify_extraction이 반환)."""

    agrees_with_candidate: bool
    corrected_value: float | None = None
    reason: str


CROSS_CHECK_TOOL_SCHEMA = {
    "name": "verify_extracted_value",
    "description": "주어진 발췌문에서 이미 추출된 후보 수치가 실제로 지정된 항목의 값인지 "
    "독립적으로 재확인한다. 같은 발췌문에 여러 시설/숫자가 섞여 있을 수 있으므로, "
    "후보 수치가 맞는지, 아니면 다른 숫자가 더 적합한지 판단한다.",
    "input_schema": {
        "type": "object",
        "properties": {
            "agrees_with_candidate": {"type": "boolean"},
            "corrected_value": {
                "type": ["number", "null"],
                "description": "agrees_with_candidate=false이고 더 적합한 값을 찾았으면 그 값, 아니면 null.",
            },
            "reason": {"type": "string"},
        },
        "required": ["agrees_with_candidate", "corrected_value", "reason"],
        "additionalProperties": False,
    },
}


class DebtRollforwardLocation(BaseModel):
    """check_roll_forward(Pillar C-1) 실제 연결의 XBRL-실패 보완 경로가
    쓰는 반환값 — 숫자를 "계산"하지 않는다, 어느 구절에 어느 값이 있는지
    "위치"만 찾는다(표/행/열/단위 식별). 각 *_text 필드는 원문에 그대로
    등장하는 리터럴 구절이어야 한다 — 코드가 거기서 숫자를 뽑고, 단위
    적용과 ε 계산도 코드가 한다(사용자 지침: LLM은 위치만, 계산은 코드)."""

    found: bool
    debt_scope_description: str = Field(
        description="원문 자체의 표현으로 이 증감표가 다루는 채무 범위를 설명(예: "
        "'총 장기부채(유동분 포함)', '비유동 장기부채만', 'Transco 자회사 장기부채만'). "
        "추측하지 말고 원문에 쓰인 대로.",
    )
    unit_declared: Literal["actual", "thousands", "millions"] | None = Field(
        default=None, description="이 표/문단 자체에 명시된 단위 선언. 선언이 없으면 null(금액 크기로 추정 금지).",
    )
    beginning_balance_text: str | None = Field(default=None, description="기초 잔액이 포함된, 원문에 그대로 있는 구절(리터럴 인용).")
    issuances_text: str | None = Field(default=None, description="발행/인출 금액이 포함된 리터럴 구절.")
    repayments_text: str | None = Field(default=None, description="상환 금액이 포함된 리터럴 구절.")
    other_adjustments_text: str | None = Field(
        default=None, description="환율·인수·비현금 변동 등 기타 조정이 공시에 명시된 경우만(없으면 null, 추측 금지).",
    )
    ending_balance_text: str | None = Field(default=None, description="기말 잔액이 포함된 리터럴 구절.")


DEBT_ROLLFORWARD_LOCATION_TOOL_SCHEMA = {
    "name": "locate_debt_rollforward",
    "description": "Locate (do NOT compute) the beginning balance, issuances, repayments, and ending "
    "balance of a debt roll-forward disclosed in this filing excerpt — quote the exact literal substring "
    "containing each value, state the debt scope in the filing's own words, and the unit ONLY if "
    "explicitly declared. Return found=false if no comparable roll-forward/breakdown exists here.",
    "input_schema": {
        "type": "object",
        "properties": {
            "found": {"type": "boolean"},
            "debt_scope_description": {"type": "string"},
            "unit_declared": {"anyOf": [{"type": "string", "enum": ["actual", "thousands", "millions"]}, {"type": "null"}]},
            "beginning_balance_text": {"type": ["string", "null"]},
            "issuances_text": {"type": ["string", "null"]},
            "repayments_text": {"type": ["string", "null"]},
            "other_adjustments_text": {"type": ["string", "null"]},
            "ending_balance_text": {"type": ["string", "null"]},
        },
        "required": [
            "found", "debt_scope_description", "unit_declared",
            "beginning_balance_text", "issuances_text", "repayments_text",
            "other_adjustments_text", "ending_balance_text",
        ],
        "additionalProperties": False,
    },
}
