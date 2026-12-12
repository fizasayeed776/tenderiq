import logging
from datetime import timedelta

from celery import shared_task
from django.contrib.auth import get_user_model
from django.utils import timezone

from .models import CapabilityDoc, Notification, Proposal, ProposalSection, Requirement, Rfp
from .services import analysis, drafting, rag
from .services.documents import extract_text, friendly_processing_error

log = logging.getLogger(__name__)


def _set(obj, **fields):
    for key, value in fields.items():
        setattr(obj, key, value)
    obj.save(update_fields=list(fields))


@shared_task
def process_rfp(rfp_id):
    """OCR/text extraction -> summary + deadline -> requirements checklist -> RAG fit scoring."""
    try:
        rfp = Rfp.objects.get(id=rfp_id)
    except Rfp.DoesNotExist:
        return
    progress = lambda msg: _set(rfp, progress=msg[:250])  # noqa: E731
    try:
        _set(rfp, status="processing", error="", progress="Reading document")
        text, pages, ocr_pages = extract_text(rfp.file.path, progress)
        if len(text.strip()) < 50:
            raise ValueError("No readable text found in this file.")
        _set(rfp, extracted_text=text, page_count=pages, ocr_pages=ocr_pages)

        progress("Understanding the RFP")
        meta = analysis.analyze_rfp(text)
        fields = {"summary": meta["summary"], "issuer": meta["issuer"]}
        fields["detected_deadline"] = meta["deadline"]
        if not rfp.deadline and meta["deadline"]:
            fields.update(deadline=meta["deadline"], reminder_stage=0)
        _set(rfp, **fields)

        progress("Extracting requirements")
        reqs = analysis.extract_requirements(text, progress)
        rfp.requirements.all().delete()
        Requirement.objects.bulk_create(
            [Requirement(rfp=rfp, workspace_id=rfp.workspace_id, order=i, **r) for i, r in enumerate(reqs)]
        )

        progress("Scoring fit against capability library")
        basic_matching = rag.score_requirements(rfp, progress)
        _set(rfp, status="ready", progress="Done", error="", ai_unavailable=basic_matching)
        Proposal.objects.filter(rfp=rfp).update(ai_unavailable=basic_matching)
        log.info(
            "process_rfp completed: RFP %s in workspace %s is Ready",
            rfp.id,
            rfp.workspace_id,
        )
        check_deadlines.delay()
    except Exception as exc:  # noqa: BLE001
        log.exception("process_rfp failed for RFP %s in workspace %s", rfp.id, rfp.workspace_id)
        _set(rfp, status="failed", error=friendly_processing_error(exc), progress="")


@shared_task
def rescore_rfp(rfp_id):
    try:
        rfp = Rfp.objects.get(id=rfp_id)
    except Rfp.DoesNotExist:
        return
    try:
        _set(rfp, status="processing", progress="Re-scoring requirements", error="")
        basic_matching = rag.score_requirements(rfp, lambda m: _set(rfp, progress=m[:250]))
        _set(rfp, status="ready", progress="Done", error="", ai_unavailable=basic_matching)
        Proposal.objects.filter(rfp=rfp).update(ai_unavailable=basic_matching)
    except Exception as exc:  # noqa: BLE001
        log.exception("rescore failed")
        _set(
            rfp,
            status="ready",
            error="Re-scoring did not complete. Your previous fit scores are unchanged. Please try again.",
            progress="",
        )


@shared_task
def index_document(doc_id):
    try:
        doc = CapabilityDoc.objects.get(id=doc_id)
    except CapabilityDoc.DoesNotExist:
        return
    try:
        _set(doc, status="processing", error="", progress="Reading document")
        rag.index_document(doc, lambda m: _set(doc, progress=m[:250]))
        _set(doc, status="ready", progress="")
    except Exception as exc:  # noqa: BLE001
        log.exception("index_document failed")
        _set(doc, status="failed", error=friendly_processing_error(exc), progress="")


@shared_task
def draft_proposal(rfp_id):
    try:
        rfp = Rfp.objects.get(id=rfp_id)
        proposal = rfp.proposal
    except (Rfp.DoesNotExist, Proposal.DoesNotExist):
        return
    try:
        reqs = list(rfp.requirements.all())
        sections = []
        claims_replaced = 0
        for i, (title, instruction) in enumerate(drafting.SECTIONS):
            _set(proposal, status="drafting", progress=f"Writing section {i + 1} of {len(drafting.SECTIONS)}: {title}")
            content, replaced = drafting.write_section(title, instruction, rfp, reqs)
            claims_replaced += replaced
            content = drafting.remove_citation_markers(content)
            sections.append(
                ProposalSection(
                    proposal=proposal,
                    workspace_id=rfp.workspace_id,
                    order=i,
                    title=title,
                    content=content,
                    is_ai_draft=True,
                )
            )
        proposal.sections.all().delete()
        ProposalSection.objects.bulk_create(sections)
        _set(
            proposal,
            status="ready",
            progress="",
            error="",
            ai_unavailable=rfp.ai_unavailable,
            claims_replaced=claims_replaced,
        )
    except Exception as exc:  # noqa: BLE001
        log.exception("draft_proposal failed")
        _set(
            proposal,
            status="ready" if proposal.sections.exists() else "failed",
            error="The new draft could not be completed. Your previous proposal content is unchanged.",
            progress="",
        )


ESCALATION = (7, 3, 1, 0)  # days before the deadline
LEVELS = {1: "info", 2: "warning", 3: "urgent", 4: "critical"}


@shared_task
def check_deadlines():
    """Escalating reminders: 7 days (info) -> 3 days (warning) -> 1 day (urgent) -> due/overdue (critical)."""
    today = timezone.localdate()
    for rfp in Rfp.objects.filter(deadline__isnull=False, is_submitted=False):
        days_left = (rfp.deadline - today).days
        stage = sum(1 for t in ESCALATION if days_left <= t)
        if stage <= rfp.reminder_stage or stage == 0:
            continue
        if days_left > 1:
            when = f"is due in {days_left} days"
        elif days_left == 1:
            when = "is due tomorrow"
        elif days_left == 0:
            when = "is due TODAY"
        else:
            when = f"deadline passed {-days_left} day(s) ago"
        message = f"{rfp.title or 'RFP'} {when} ({rfp.deadline:%d %b %Y})."
        users = get_user_model().objects.filter(
            is_active=True,
            workspace_membership__workspace_id=rfp.workspace_id,
        )
        Notification.objects.bulk_create(
            [
                Notification(
                    user=u,
                    rfp=rfp,
                    workspace_id=rfp.workspace_id,
                    message=message,
                    level=LEVELS[stage],
                )
                for u in users
            ]
        )
        _set(rfp, reminder_stage=stage)
