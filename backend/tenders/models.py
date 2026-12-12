import os
import secrets
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import models, transaction
from django.utils import timezone
from pgvector.django import VectorField

User = settings.AUTH_USER_MODEL


def generate_invite_code():
    return secrets.token_urlsafe(32)


def rfp_upload_path(instance, filename):
    extension = os.path.splitext(filename)[1].lower()
    return f"rfps/{instance.workspace_id}/{uuid.uuid4().hex}{extension}"


def library_upload_path(instance, filename):
    extension = os.path.splitext(filename)[1].lower()
    return f"library/{instance.workspace_id}/{uuid.uuid4().hex}{extension}"


class Workspace(models.Model):
    name = models.CharField(max_length=255)
    invite_code = models.CharField(max_length=64, unique=True, default=generate_invite_code)
    owner = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="owned_workspaces"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self):
        return self.name


class WorkspaceMembership(models.Model):
    workspace = models.ForeignKey(Workspace, on_delete=models.PROTECT, related_name="memberships")
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="workspace_membership")
    created_at = models.DateTimeField(auto_now_add=True)


def workspace_for(user):
    return user.workspace_membership.workspace


def get_or_create_empty_owned_workspace(user):
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        workspace = (
            Workspace.objects.filter(owner_id=user.pk, memberships__isnull=True)
            .order_by("created_at", "id")
            .first()
        )
        if workspace is not None:
            return workspace

        name = user.get_full_name() or user.first_name or user.username
        return Workspace.objects.create(name=f"{name}'s workspace", owner_id=user.pk)


class Rfp(models.Model):
    STATUS = [("queued", "Queued"), ("processing", "Processing"), ("ready", "Ready"), ("failed", "Failed")]

    owner = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name="rfps"
    )
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="rfps")
    title = models.CharField(max_length=255, blank=True)
    file = models.FileField(upload_to=rfp_upload_path)
    status = models.CharField(max_length=20, choices=STATUS, default="queued")
    progress = models.CharField(max_length=255, blank=True)
    error = models.TextField(blank=True)
    ai_unavailable = models.BooleanField(default=False)
    extracted_text = models.TextField(blank=True)
    page_count = models.PositiveIntegerField(default=0)
    ocr_pages = models.PositiveIntegerField(default=0)
    summary = models.TextField(blank=True)
    issuer = models.CharField(max_length=255, blank=True)
    deadline = models.DateField(null=True, blank=True)
    detected_deadline = models.DateField(null=True, blank=True)
    reminder_stage = models.PositiveSmallIntegerField(default=0)
    is_submitted = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title or f"RFP {self.pk}"


class Requirement(models.Model):
    COMPLIANCE = [
        ("pending", "Pending"),
        ("compliant", "Compliant"),
        ("partial", "Partially compliant"),
        ("non_compliant", "Non-compliant"),
    ]

    rfp = models.ForeignKey(Rfp, on_delete=models.CASCADE, related_name="requirements")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="requirements")
    order = models.PositiveIntegerField(default=0)
    text = models.TextField()
    category = models.CharField(max_length=40, default="Other")
    mandatory = models.BooleanField(default=True)
    fit_score = models.PositiveSmallIntegerField(null=True, blank=True)
    fit_is_basic = models.BooleanField(default=False)
    fit_is_unverified = models.BooleanField(default=False)
    fit_reason = models.TextField(blank=True)
    fit_evidence_quote = models.TextField(blank=True)
    matched_sources = models.JSONField(default=list, blank=True)
    compliance_status = models.CharField(max_length=20, choices=COMPLIANCE, default="pending")
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["order", "id"]


class CapabilityDoc(models.Model):
    TYPES = [("capability", "Capability / company profile"), ("past_proposal", "Past winning proposal")]
    STATUS = [("queued", "Queued"), ("processing", "Processing"), ("ready", "Ready"), ("failed", "Failed")]

    uploaded_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="library_docs")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="library_docs")
    title = models.CharField(max_length=255, blank=True)
    doc_type = models.CharField(max_length=20, choices=TYPES, default="capability")
    file = models.FileField(upload_to=library_upload_path)
    status = models.CharField(max_length=20, choices=STATUS, default="queued")
    progress = models.CharField(max_length=255, blank=True)
    error = models.TextField(blank=True)
    looks_like_rfp = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class Chunk(models.Model):
    doc = models.ForeignKey(CapabilityDoc, on_delete=models.CASCADE, related_name="chunks")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="chunks")
    position = models.PositiveIntegerField(default=0)
    content = models.TextField()
    embedding = VectorField(dimensions=384)


class Proposal(models.Model):
    STATUS = [("drafting", "Drafting"), ("ready", "Ready"), ("failed", "Failed")]

    rfp = models.OneToOneField(Rfp, on_delete=models.CASCADE, related_name="proposal")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="proposals")
    title = models.CharField(max_length=255)
    status = models.CharField(max_length=20, choices=STATUS, default="drafting")
    progress = models.CharField(max_length=255, blank=True)
    error = models.TextField(blank=True)
    ai_unavailable = models.BooleanField(default=False)
    claims_replaced = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class ProposalSection(models.Model):
    proposal = models.ForeignKey(Proposal, on_delete=models.CASCADE, related_name="sections")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="proposal_sections")
    order = models.PositiveIntegerField(default=0)
    title = models.CharField(max_length=255)
    content = models.TextField(blank=True)
    is_ai_draft = models.BooleanField(default=False)
    last_editor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["order", "id"]


class Notification(models.Model):
    LEVELS = [("info", "Info"), ("warning", "Warning"), ("urgent", "Urgent"), ("critical", "Critical")]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notifications")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="notifications")
    rfp = models.ForeignKey(Rfp, null=True, blank=True, on_delete=models.CASCADE, related_name="notifications")
    message = models.CharField(max_length=500)
    level = models.CharField(max_length=10, choices=LEVELS, default="info")
    read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
