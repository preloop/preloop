"""Endpoints for managing issue compliance."""

import json
import logging
import os
from datetime import datetime
from typing import Dict, List
from uuid import UUID

import openai
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.common import (
    get_compliance_prompts_from_config,
    load_compliance_prompts_config,
)
from preloop.config import Settings, get_settings
from preloop.models.crud import (
    CRUDAIModel,
    CRUDIssue,
    CRUDIssueComplianceResult,
    CRUDOrganization,
    CRUDProject,
)
from preloop.models.crud.issue import issue_text_unchanged
from preloop.models.crud.issue_duplicate import crud_issue_duplicate
from preloop.models.db.session import get_db_session as get_db
from preloop.models.models.account import Account
from preloop.models.models.ai_model import AIModel
from preloop.models.models.issue import Issue
from preloop.models.models.issue_compliance_result import IssueComplianceResult
from preloop.models.models.organization import Organization
from preloop.models.models.project import Project
from preloop.models.models.user import User
from preloop.schemas.issue import IssueResponse, IssueUpdate
from preloop.schemas.issue_compliance import (
    CompliancePromptMetadata,
    ComplianceSuggestionResponse,
    ComplianceWorkflow,
    IssueComplianceBatchRequest,
    IssueComplianceBatchResponse,
    IssueComplianceResultCreate,
    IssueComplianceResultResponse,
)
from preloop.services.aux_model_retry import call_with_aux_retry
from preloop.services.model_credentials import (
    AuxApiKeyMissingError,
    build_aux_openai_client,
    get_aux_openai_sdk_extra_kwargs,
    resolve_model_call_credentials,
)
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

from .issues import (
    checked_client,
    require_check_scope,
    reviewed_issue,
    update_issue,
    verified_update,
)

logger = logging.getLogger(__name__)

router = APIRouter()
work_router = APIRouter()

crud_issue = CRUDIssue(Issue)
crud_issue_compliance_result = CRUDIssueComplianceResult(IssueComplianceResult)
crud_ai_model = CRUDAIModel(AIModel)
crud_project = CRUDProject(Project)
crud_organization = CRUDOrganization(Organization)


@work_router.get("/work/requirements")
@require_permission("view_issues")
def requirements(
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[CompliancePromptMetadata]:
    """List requirements for stored scores even when checks are unavailable."""
    return get_compliance_prompts_from_config(settings.PROMPTS_FILE)


@router.get(
    "/issue_compliance_prompts",
    response_model=List[CompliancePromptMetadata],
    tags=["Issues"],
)
async def get_compliance_prompts(
    settings: Settings = Depends(get_settings),
) -> List[CompliancePromptMetadata]:
    """Get a list of available compliance prompts."""
    return get_compliance_prompts_from_config(settings.PROMPTS_FILE)


def _calculate_issue_compliance(
    issue_id: str,
    prompt_name: str,
    db: Session,
    current_user: Account,
    settings: Settings,
) -> IssueComplianceResultResponse:
    """Get or calculate the compliance result for a given issue."""

    prompts_config = load_compliance_prompts_config(settings.PROMPTS_FILE)
    prompt_data = prompts_config.get(prompt_name)

    if not prompt_data:
        raise HTTPException(
            status_code=404, detail=f"Prompt '{prompt_name}' not found."
        )

    prompt_template = ComplianceWorkflow(**prompt_data)

    existing_result = crud_issue_compliance_result.get_by_issue_id_and_prompt_id(
        db, issue_id=issue_id, prompt_id=prompt_name, account_id=current_user.account_id
    )
    if existing_result:
        existing_result.short_name = prompt_template.short_name
        return existing_result

    issue = crud_issue.get(db, id=issue_id, account_id=current_user.account_id)
    if not issue:
        raise HTTPException(status_code=404, detail="Issue not found")

    checked_text = (issue.title, issue.description)
    project = crud_project.get(
        db, id=issue.project_id, account_id=current_user.account_id
    )
    if not project:
        raise HTTPException(status_code=404, detail="Issue not found")

    default_model = crud_ai_model.get_default_active_model(
        db, account_id=current_user.account_id
    )
    if not default_model:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "no_default_ai_model",
                "message": "No default AI model configured. Set one under Models.",
            },
        )

    evaluate_prompt = prompt_template.evaluate

    user_prompt = evaluate_prompt.user.format(
        issue_title=issue.title or "N/A",
        issue_description=issue.description or "No description provided.",
        project_name=project.name,
    )

    messages: List[Dict[str, str]] = [
        {"role": "system", "content": evaluate_prompt.system},
        {"role": "user", "content": user_prompt},
    ]

    try:
        creds_kwargs = resolve_model_call_credentials(default_model, db=db)
        try:
            client = build_aux_openai_client(
                openai,
                default_model,
                creds_kwargs,
                static_key_fallback=os.getenv("OPENAI_API_KEY"),
            )
        except AuxApiKeyMissingError:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "ai_model_key_missing",
                    "message": "The default AI model has no API key configured.",
                },
            ) from None
        aux_extras = get_aux_openai_sdk_extra_kwargs(
            default_model,
            call_site_kwargs={
                "model": default_model.model_identifier,
                "messages": messages,
                "response_format": {"type": "json_object"},
            },
        )

        response = call_with_aux_retry(
            lambda: client.chat.completions.create(
                model=default_model.model_identifier,
                messages=messages,
                response_format={"type": "json_object"},
                **aux_extras,
            ),
            operation_name="issue_compliance_check",
            provider=getattr(default_model, "provider_name", None),
        )
        llm_response_text = response.choices[0].message.content.strip()

        response_obj = json.loads(llm_response_text)

        compliance_factor = response_obj.get("compliance_factor")
        reason = response_obj.get("reason")
        suggestion = response_obj.get("suggestion")
        annotated_description = response_obj.get("annotated_description")

    except openai.APIError as e:
        # Upstream model failure: a bad gateway, not a server bug.
        logger.warning("AI compliance check failed upstream: %s", type(e).__name__)
        raise HTTPException(
            status_code=502,
            detail={"code": "ai_model_error", "message": "AI model API error"},
        )
    except ModelGatewayAPIError as exc:
        logger.warning("AI compliance check did not recover: %s", type(exc).__name__)
        raise HTTPException(
            status_code=exc.status_code,
            detail="AI model is rate limited; retry later.",
            headers=exc.response_headers(),
        )
    except (ValueError, IndexError) as e:
        raise HTTPException(
            status_code=500, detail=f"Error parsing AI model response: {e}"
        )

    compliance_result_in = IssueComplianceResultCreate(
        issue_id=issue_id,
        prompt_id=prompt_name,
        name=prompt_template.name,
        compliance_factor=compliance_factor,
        reason=reason,
        suggestion=suggestion,
        annotated_description=annotated_description,
    )

    if not issue_text_unchanged(db, issue, checked_text):
        raise HTTPException(409, "The issue changed. Review again.")
    new_result = crud_issue_compliance_result.create(
        db, obj_in=compliance_result_in.model_dump()
    )

    new_result.short_name = prompt_template.short_name
    return new_result


@router.post(
    "/issue_compliance/batch",
    response_model=IssueComplianceBatchResponse,
    tags=["Issues"],
)
def get_issue_compliance_batch(
    body: IssueComplianceBatchRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    settings: Settings = Depends(get_settings),
) -> IssueComplianceBatchResponse:
    """Return stored compliance results for many issues in one query.

    Read-only and cheap: it never calls a model. Lists use this instead of
    one ``GET /issue_compliance/{id}`` per row; scoring an issue stays an
    explicit per-issue action.
    """
    prompts_config = load_compliance_prompts_config(settings.PROMPTS_FILE)
    prompt_data = prompts_config.get(body.prompt_name)
    if not prompt_data:
        raise HTTPException(
            status_code=404, detail=f"Prompt '{body.prompt_name}' not found."
        )
    short_name = prompt_data.get("short_name", "N/A")
    rows = crud_issue_compliance_result.get_for_issues_and_prompt(
        db,
        issue_ids=list(dict.fromkeys(body.issue_ids)),
        prompt_id=body.prompt_name,
        account_id=current_user.account_id,
    )
    results = {}
    for row in rows:
        row.short_name = short_name
        results[str(row.issue_id)] = IssueComplianceResultResponse.model_validate(row)
    return IssueComplianceBatchResponse(results=results)


def _check_subject(
    issue_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> None:
    """Authorize the subject before reading or calculating a result."""
    require_check_scope(db, current_user, [issue_id])


@router.get(
    "/issue_compliance/{issue_id}",
    dependencies=[Depends(_check_subject)],
    response_model=IssueComplianceResultResponse,
    tags=["Issues"],
)
@require_permission("view_issues")
def get_issue_compliance(
    issue_id: str,
    prompt_name: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    settings: Settings = Depends(get_settings),
):
    """Get or calculate the compliance result for a given issue."""
    return _calculate_issue_compliance(
        issue_id=issue_id,
        prompt_name=prompt_name,
        db=db,
        current_user=current_user,
        settings=settings,
    )


@router.get(
    "/issue_compliance_suggestion/{issue_id}",
    dependencies=[Depends(_check_subject)],
    response_model=ComplianceSuggestionResponse,
)
@require_permission("view_issues")
def get_compliance_improvement_suggestion(
    issue_id: str,
    prompt_name: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    settings: Settings = Depends(get_settings),
):
    """Generate a compliance improvement suggestion for a given issue."""
    compliance_result = _calculate_issue_compliance(
        issue_id=issue_id,
        prompt_name=prompt_name,
        db=db,
        current_user=current_user,
        settings=settings,
    )

    issue = crud_issue.get(db, id=issue_id, account_id=current_user.account_id)
    if not issue:
        raise HTTPException(status_code=404, detail="Issue not found")

    # Authorization check
    project = crud_project.get(
        db, id=issue.project_id, account_id=current_user.account_id
    )
    organization = (
        crud_organization.get(
            db, id=project.organization_id, account_id=current_user.account_id
        )
        if project
        else None
    )
    if (
        not organization
        or not organization.tracker
        or organization.tracker.account_id != current_user.account_id
    ):
        raise HTTPException(status_code=403, detail="Access denied")

    default_model = crud_ai_model.get_default_active_model(
        db, account_id=current_user.account_id
    )
    if not default_model:
        logger.error("No default active AI model configured.")
        raise HTTPException(
            status_code=500, detail="No default active AI model configured."
        )

    prompts_config = load_compliance_prompts_config(settings.PROMPTS_FILE)
    prompt_data = prompts_config.get(prompt_name)
    if not prompt_data:
        raise HTTPException(
            status_code=404, detail=f"Prompt '{prompt_name}' not found."
        )

    try:
        prompt_template = ComplianceWorkflow(**prompt_data)
    except Exception as e:
        logger.error(
            f"Error parsing prompt template '{prompt_name}': {type(e).__name__}"
        )
        raise HTTPException(
            status_code=500, detail=f"Invalid prompt configuration for '{prompt_name}'."
        )

    improvement_prompt = prompt_template.propose_improvement
    if not improvement_prompt:
        raise HTTPException(
            status_code=500,
            detail=f"'propose_improvement' section not found for prompt '{prompt_name}'.",
        )

    system_prompt = improvement_prompt.system
    user_prompt = improvement_prompt.user.format(
        issue_title=issue.title,
        issue_description=issue.description or "",
        project_name=project.name,
        compliance_score=compliance_result.compliance_factor,
        compliance_reason=compliance_result.reason,
        compliance_suggestion=compliance_result.suggestion,
    )

    creds_kwargs = resolve_model_call_credentials(default_model, db=db)
    try:
        client = build_aux_openai_client(
            openai,
            default_model,
            creds_kwargs,
            include_api_base=True,
            static_key_fallback=os.getenv("OPENAI_API_KEY"),
        )
    except AuxApiKeyMissingError:
        raise HTTPException(
            status_code=500, detail="OpenAI API key not configured."
        ) from None
    compliance_messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    aux_extras = get_aux_openai_sdk_extra_kwargs(
        default_model,
        call_site_kwargs={
            "model": default_model.model_identifier,
            "messages": compliance_messages,
            "response_format": {"type": "json_object"},
        },
    )
    try:
        llm_response = call_with_aux_retry(
            lambda: client.chat.completions.create(
                model=default_model.model_identifier,
                messages=compliance_messages,
                response_format={"type": "json_object"},
                **aux_extras,
            ),
            operation_name="issue_compliance_suggestion",
            provider=getattr(default_model, "provider_name", None),
        )
        suggestion_data = json.loads(llm_response.choices[0].message.content)
        return ComplianceSuggestionResponse(**suggestion_data)

    except openai.APIError as e:
        logger.error(f"OpenAI API call failed: {type(e).__name__}")
        raise HTTPException(
            status_code=500, detail="Failed to get compliance suggestion from AI model."
        )
    except ModelGatewayAPIError as exc:
        logger.warning(
            "AI compliance suggestion did not recover: %s", type(exc).__name__
        )
        raise HTTPException(
            status_code=exc.status_code,
            detail="AI model is rate limited; retry later.",
            headers=exc.response_headers(),
        )


@router.patch(
    "/issue_compliance_update/{issue_id}", response_model=IssueResponse, tags=["Issues"]
)
@require_permission("edit_issues")
async def update_issue_content(
    issue_id: str,
    issue_update: IssueUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Update the title and description of an issue and sync to tracker."""
    # Verify the issue belongs to the caller's account BEFORE any destructive
    # writes: the deletes below are not account-scoped (cross-account IDOR).
    owned_issue = crud_issue.get(db, id=issue_id, account_id=current_user.account_id)
    if not owned_issue:
        raise HTTPException(status_code=404, detail="Issue not found.")

    # Delete any existing compliance results for this issue
    crud_issue_compliance_result.delete_by_issue_id(db, issue_id=issue_id)

    # Remove any duplicate pairs associated with this issue
    crud_issue_duplicate.remove_by_issue_id(db, issue_id=issue_id)

    # Convert the compliance-specific update schema to the general API update schema
    api_issue_update = IssueUpdate(
        title=issue_update.title,
        description=issue_update.description,
        comment="Issue content updated for compliance.",
    )

    # Call the centralized update_issue function which handles DB and tracker updates
    return await update_issue(
        issue_id=issue_id,
        issue_update=api_issue_update,
        db=db,
        current_user=current_user,
    )


class ReviewedWording(BaseModel):
    """An explicitly reviewed edit, bound to the text it replaces."""

    revision: datetime
    title: str = Field(min_length=1, max_length=255)
    description: str


@work_router.patch("/work/compliance/{issue_id}")
@require_permission("edit_issues")
def apply_wording(
    issue_id: UUID,
    body: ReviewedWording,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, str]:
    """Invalidate evidence only after reading back the requested wording."""
    from preloop.tools.utils import run_async

    ensure_permission_in_oss(db, current_user, "edit_issues")
    issue = reviewed_issue(db, current_user, issue_id, body.revision)
    client = run_async(checked_client(db, current_user, issue))
    status = run_async(
        verified_update(
            db, client, issue, title=body.title, description=body.description
        )
    )
    crud_issue_duplicate.remove_by_issue_id(db, issue_id=str(issue_id))
    return {"status": status}
