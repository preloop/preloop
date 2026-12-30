"""Email the Delivery Report to its recipients (#2020).

Both kinds of report go out the same way once a run has finished: the
deterministic report (no model call) and the assessed one. Recipients come
from the account policy (the account owner, or a sponsoring lead), minus
the people who opted out. Every email carries the report link and a signed
opt-out link; the same link is the ``List-Unsubscribe`` header, and a POST
to it opts out in one click (RFC 8058).

A run sends at most once: the outcome is stored on the result as
``distribution``, and a result that already has one is not sent again.
"""

from __future__ import annotations

import asyncio
import html
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence
from urllib.parse import quote

from preloop.services.delivery_report import (
    PURPOSE_PARTIAL,
    DeliveryReportPolicy,
    _summary_lines,
    change_detail_lines,
    jira_verdict_lines,
)

logger = logging.getLogger(__name__)

#: Result key holding the send outcome.
DISTRIBUTION_KEY = "distribution"
#: Rows per section in the email; the report page has the rest.
EMAIL_ITEMS = 10
OPT_OUT_PATH = "/api/v1/delivery-report/opt-out"
#: SMTP socket timeout, so a stuck relay cannot hold the run open.
SEND_TIMEOUT_SECONDS = 30.0


def _base_url() -> str:
    from preloop.config import settings

    return str(settings.preloop_url).rstrip("/")


def report_url(execution_id: Any) -> str:
    """The console page of one report."""
    return f"{_base_url()}/console/delivery-reports/{execution_id}"


def opt_out_url(*, user_id: Any, account_id: Any, email: str) -> str:
    """The signed opt-out link for one recipient of one account's report."""
    from preloop.utils.tokens import create_report_opt_out_token

    token = create_report_opt_out_token(
        user_id=user_id, account_id=account_id, email=email
    )
    return f"{_base_url()}{OPT_OUT_PATH}?token={quote(token)}"


def _day(value: Any) -> str:
    text = str(value or "")
    return text[:10] if text else "start"


def email_subject(report: Mapping[str, Any]) -> str:
    """``Delivery report 2026-10-18 to 2026-10-25: 12 shipped, 3 need you``."""
    window = report.get("window") or {}
    summary = report.get("summary") or {}
    needs = len(report.get("needs_you") or [])
    shipped = summary.get("shipped", len(report.get("shipped") or []))
    return (
        f"Delivery report {_day(window.get('from'))} to {_day(window.get('to'))}: "
        f"{shipped} shipped, {needs} need{'s' if needs == 1 else ''} you"
    )


def _label(item: Mapping[str, Any]) -> str:
    return f"{item.get('ref') or ''} {item.get('title') or ''}".strip()


def _needs_line(item: Mapping[str, Any]) -> str:
    kind = item.get("kind")
    if kind == "reopen_request":
        return f"Proposed reopen: {_label(item)}"
    if kind == "follow_up":
        return f"Proposed follow-up: {_label(item)}"
    if kind == "closed_unverified":
        if item.get("verdict") == PURPOSE_PARTIAL:
            criteria = (
                "; ".join(item.get("unmet_criteria") or []) or "criteria unchecked"
            )
            return f"Closed, partly covered: {_label(item)}. Not shown met: {criteria}"
        return f"Closed with an evidence gap: {_label(item)}"
    if kind == "risk":
        return f"Risk ({', '.join(item.get('flags') or [])}): {_label(item)}"
    return f"Open {item.get('age_days')} days: {_label(item)}"


def cost_line(report: Mapping[str, Any]) -> str:
    """Format the stored average only for an authorized, individual recipient."""
    snapshot = report.get("pull_request_cost") or {}
    metric = snapshot.get("per_pull_request") or {}
    if not metric.get("shown") or metric.get("mean") is None:
        return ""
    amount = metric["mean"]
    value = f"${amount:.4f}" if 0 < amount < 0.01 else f"${amount:.2f}"
    note = " Sessions not counted." if snapshot.get("sessions") == "left_out" else ""
    return f"Cost per pull request: {value} est. ({metric['counted']} of {metric['of']}).{note}"


def render_email(
    report: Mapping[str, Any], *, link: str, opt_out: str, include_cost: bool = False
) -> tuple[str, str, str]:
    """The subject, plain text and HTML of one report email.

    Args:
        report: The finalized report document.
        link: The report page.
        opt_out: The recipient's opt-out link.
        include_cost: Whether this individual may see cost.

    Returns:
        ``(subject, text, html)``.
    """
    subject = email_subject(report)
    needs = list(report.get("needs_you") or [])
    shipped = [c for c in report.get("shipped") or [] if isinstance(c, Mapping)]
    summary = report.get("summary") or {}

    lines = list(_summary_lines(summary))
    if include_cost and (line := cost_line(report)):
        lines.insert(1, line)
    text: List[str] = [subject, "", *lines, "", "Needs you:"]
    for item in needs[:EMAIL_ITEMS]:
        text.append(f"- {_needs_line(item)}")
    if not needs:
        text.append("- Nothing needs you this period.")
    text += ["", "Shipped:"]
    for change in shipped[:EMAIL_ITEMS]:
        text.append(f"- {_label(change)}")
        text.extend(f"  {line}" for line in change_detail_lines(change))
    if not shipped:
        text.append("- Nothing merged in the window.")
    jira = jira_verdict_lines(report)
    setup_url = (
        report["jira_verdicts"]["docs_url"]
        if jira and report["jira_verdicts"]["not_enabled"]
        else None
    )
    if jira:
        text += ["", *jira]
        if setup_url:
            text.append(f"Set up Jira verdicts: {setup_url}")
    hidden = max(len(needs) - EMAIL_ITEMS, 0) + max(len(shipped) - EMAIL_ITEMS, 0)
    if hidden:
        text.append(f"{hidden} more on the report page.")
    text += [
        "",
        f"Full report: {link}",
        "",
        "You receive this because you are the report's recipient for this "
        "account. Stop these emails:",
        opt_out,
    ]

    def esc(value: Any) -> str:
        return html.escape(str(value), quote=True)

    def items(rows: Sequence[str], empty: str) -> str:
        if not rows:
            return f"<p>{esc(empty)}</p>"
        return "<ul>" + "".join(f"<li>{row}</li>" for row in rows) + "</ul>"

    summary_html = "".join(
        f"<p>{esc(line.removeprefix('- '))}</p>" for line in lines if line
    )
    needs_html = [esc(_needs_line(i)) for i in needs[:EMAIL_ITEMS]]
    shipped_html = []
    for change in shipped[:EMAIL_ITEMS]:
        label = esc(_label(change))
        url = change.get("url")
        head = f'<a href="{esc(url)}">{label}</a>' if url else label
        details = "".join(
            f'<br><span style="color:#555">{esc(line)}</span>'
            for line in change_detail_lines(change)
        )
        shipped_html.append(head + details)
    body_html = (
        '<html><body style="font-family:sans-serif;line-height:1.5">'
        f"<h2>{esc(subject)}</h2>{summary_html}"
        f"<h3>Needs you</h3>{items(needs_html, 'Nothing needs you this period.')}"
        f"<h3>Shipped</h3>{items(shipped_html, 'Nothing merged in the window.')}"
        + "".join(f"<p>{esc(line)}</p>" for line in jira)
        + (
            f'<p><a href="{esc(setup_url)}">Set up Jira verdicts</a></p>'
            if setup_url
            else ""
        )
        + (f"<p>{hidden} more on the report page.</p>" if hidden else "")
        + f'<p><a href="{esc(link)}">Open the full report</a></p>'
        '<p style="color:#777;font-size:12px">You receive this because you are '
        "the report's recipient for this account. "
        f'<a href="{esc(opt_out)}">Stop these emails</a>.</p>'
        "</body></html>"
    )
    return subject, "\n".join(text) + "\n", body_html


async def distribute_report(
    db: Any,
    *,
    flow: Any,
    execution: Any,
    report: Mapping[str, Any],
    policy: Optional[DeliveryReportPolicy],
    now: Optional[datetime] = None,
    failure_notice: bool = False,
) -> Optional[Dict[str, Any]]:
    """Email a finished report to its recipients, once.

    Nothing is sent for a report that did not complete, for a turned-off
    report, or for a result that was already distributed. A failed send to
    one recipient is recorded and does not fail the run. The blocking SMTP
    send runs in a worker thread so a slow relay does not hold the event
    loop; database reads stay on the caller's thread.

    Args:
        db: Session.
        flow: The Delivery Report flow.
        execution: The finished execution.
        report: The finalized result.
        policy: The policy the run started with; None reads the defaults.
            Recipients, opt-outs and the on switch are re-read at send time.
        now: Clock for the record.

    Returns:
        The ``distribution`` record to store on the result, or None when
        the report is not one that is sent.
    """
    from preloop.models.crud import crud_delivery_report_policy
    from preloop.services.delivery_report import DEFAULT_POLICY, resolve_policy
    from preloop.utils.email import EmailError, send_email

    expected_status = "error" if failure_notice else "success"
    if not isinstance(report, Mapping) or report.get("status") != expected_status:
        return None
    if isinstance(report.get(DISTRIBUTION_KEY), Mapping):
        return None
    policy = policy or DEFAULT_POLICY
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    account_id = getattr(flow, "account_id", None)
    # Who receives it is read now, not from the snapshot the run started
    # with, so an opt-out or a turn-off during the run is honoured at once.
    current = resolve_policy(
        crud_delivery_report_policy.get_overrides(db, account_id=account_id)
    )
    if not (policy.enabled and current.enabled):
        return {"status": "disabled", "sent_to": [], "at": stamp}
    recipients = crud_delivery_report_policy.report_recipients(
        db,
        account_id=account_id,
        recipient_rule=current.recipients,
        sponsoring_lead_user_id=current.sponsoring_lead_user_id,
        opted_out_user_ids=current.opted_out_user_ids,
    )
    if not recipients:
        return {"status": "no_recipients", "sent_to": [], "at": stamp}
    link = report_url(getattr(execution, "id", ""))
    sent: List[str] = []
    failed: List[str] = []
    from preloop.services.notification_dispatch import record_subscription
    from preloop.models.crud import notification_preferences

    def record(uid: Any, state: str, attempts: int) -> None:
        """Write one report receipt alongside its distribution."""
        record_subscription(
            db,
            account_id,
            uid,
            f"delivery_report:{execution.id}",
            "report",
            "email",
            "initial",
            state,
            attempts,
        )

    for user in recipients:
        prefs = notification_preferences.get_by_user(db, user.id)
        if prefs and not prefs.enable_email:
            record(user.id, "off", 0)
            continue
        unsubscribe = opt_out_url(
            user_id=user.id, account_id=account_id, email=user.email
        )
        if failure_notice:
            subject = "Delivery Report could not finish"
            text = (
                f"{report['reason']}\n\nView the failed run: {link}\n\n"
                f"Stop these emails: {unsubscribe}\n"
            )
            body = (
                f"<p>{html.escape(str(report['reason']))}</p>"
                f'<p><a href="{html.escape(link, quote=True)}">View the failed run</a></p>'
                f'<p><a href="{html.escape(unsubscribe, quote=True)}">Stop these emails</a></p>'
            )
        else:
            from preloop.services.work_selection import holds_permission

            include = bool(report.get("pull_request_cost")) and holds_permission(
                db, user, "view_cost"
            )
            subject, text, body = render_email(
                report, link=link, opt_out=unsubscribe, include_cost=include
            )
        for attempts in (1, 2):
            try:
                delivered = await asyncio.to_thread(
                    send_email,
                    user.email,
                    subject,
                    text,
                    body,
                    timeout=SEND_TIMEOUT_SECONDS,
                    headers={
                        "List-Unsubscribe": f"<{unsubscribe}>",
                        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
                    },
                )
                if not delivered:
                    record(user.id, "disconnected", attempts)
                    return {
                        "status": "not_configured",
                        "sent_to": sent,
                        "failed": failed,
                        "at": stamp,
                    }
                record(user.id, "sent", attempts)
                sent.append(str(user.id))
                break
            except EmailError:
                logger.warning("Could not email the delivery report")
        else:
            record(user.id, "failed", attempts)
            failed.append(str(user.id))
    return {
        "status": "failed" if failed else "sent",
        "sent_to": sent,
        "failed": failed,
        "at": stamp,
    }


async def notify_operator_of_failure(
    *, flow: Any, execution: Any, reason: str
) -> Optional[bool]:
    """Alert the instance operator when one of its own reports failed.

    Uses the admin channels every other production alert uses
    (:func:`preloop.sync.tasks.notify_admins`: product team email, Slack,
    Mattermost) and the health monitor's ``ALERT`` log line, so log-based
    alerting sees it even where no webhook is configured.

    Args:
        flow: The Delivery Report flow.
        execution: The failed run.
        reason: Plain-language failure reason.

    Returns:
        None when the account is not an operator account, True when the
        admin channels accepted the alert, False when sending it raised.
    """
    from preloop.config import settings
    from preloop.sync.tasks import notify_admins

    account_id = str(getattr(flow, "account_id", "") or "")
    if not account_id or account_id not in set(settings.operator_account_ids):
        return None
    link = report_url(getattr(execution, "id", ""))
    logger.error(
        "ALERT delivery_report_failed execution=%s category=%s",
        getattr(execution, "id", "unknown"),
        getattr(execution, "failure_category", None) or "unknown",
    )
    try:
        # SMTP and webhook calls block; keep them off the event loop.
        await asyncio.to_thread(
            notify_admins,
            "Delivery Report failed",
            f"{reason}\n\nRun: {link}",
            f"<p>{html.escape(reason)}</p>"
            f'<p><a href="{html.escape(link, quote=True)}">View the failed run</a></p>',
        )
    except Exception:
        logger.error("Could not send the Delivery Report operator alert")
        return False
    return True


async def distribute_failure(
    db: Any, *, flow: Any, execution: Any
) -> Optional[Dict[str, Any]]:
    """Send one failure notice per report run using the existing channels.

    The account's report recipients get an email; an operator account also
    alerts the admin channels. The durable claim is committed before
    sending, so repeated terminal events and concurrent workers cannot send
    the same failure twice. A relay error is recorded; it never changes the
    execution's failure status.

    Args:
        db: Database session.
        flow: The run's flow; anything but a Delivery Report is ignored.
        execution: The run that reached a terminal status.

    Returns:
        The stored notice record, or None when no notice was due (not a
        report, not a failure, or already claimed by another worker).
    """
    from preloop.models.crud import crud_flow_execution
    from preloop.services.delivery_report import is_delivery_report_flow
    from preloop.services.delivery_report_failure import (
        FAILURE_STATUSES,
        failure_report,
    )

    if not is_delivery_report_flow(flow) or execution.status not in FAILURE_STATUSES:
        return None
    if not crud_flow_execution.claim_report_failure_notice(
        db, execution_id=execution.id, account_id=flow.account_id
    ):
        return None
    report = failure_report(execution)
    try:
        record = await distribute_report(
            db,
            flow=flow,
            execution=execution,
            report=report,
            policy=None,
            failure_notice=True,
        )
    except Exception:
        logger.error("Could not send the Delivery Report failure notice")
        record = {"status": "failed", "at": datetime.now(timezone.utc).isoformat()}
    record = dict(record or {"status": "skipped"})
    alerted = await notify_operator_of_failure(
        flow=flow, execution=execution, reason=str(report["reason"])
    )
    if alerted is not None:
        record["operator_alerted"] = alerted
    crud_flow_execution.finish_report_failure_notice(
        db,
        execution_id=execution.id,
        account_id=flow.account_id,
        record=record,
    )
    return record
