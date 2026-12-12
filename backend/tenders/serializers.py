import os

from django.utils import timezone
from rest_framework import serializers

from .models import CapabilityDoc, Chunk, Notification, Proposal, ProposalSection, Requirement, Rfp, WorkspaceMembership


def display_name(user):
    return (user.get_full_name() or user.first_name or user.username) if user else ""


def display_name_in_workspace(user, workspace):
    if not user:
        return "(former member)"
    name = display_name(user)
    if not workspace:
        return name
    membership = WorkspaceMembership.objects.filter(user_id=user.id).values_list("workspace_id", flat=True).first()
    return f"{name} (former member)" if membership != workspace.id else name


ALLOWED_UPLOAD_EXTENSIONS = {".pdf", ".docx", ".txt", ".png", ".jpg", ".jpeg"}
MAX_UPLOAD_SIZE = 25 * 1024 * 1024


class ValidatedUploadSerializerMixin:
    def validate_file(self, value):
        extension = os.path.splitext(value.name)[1].lower()
        if extension == ".csv":
            raise serializers.ValidationError("CSV files are not supported. Use PDF, DOCX, TXT, PNG or JPG.")
        if extension not in ALLOWED_UPLOAD_EXTENSIONS:
            raise serializers.ValidationError("Choose a PDF, DOCX, TXT, PNG, JPG or JPEG file.")
        if value.size > MAX_UPLOAD_SIZE:
            raise serializers.ValidationError("The file is larger than 25 MB. Choose a smaller file.")
        return value


class RfpSerializer(ValidatedUploadSerializerMixin, serializers.ModelSerializer):
    file = serializers.FileField(write_only=True)
    owner_name = serializers.SerializerMethodField()
    req_total = serializers.SerializerMethodField()
    req_mandatory = serializers.SerializerMethodField()
    avg_fit = serializers.SerializerMethodField()
    scoring_state = serializers.SerializerMethodField()
    days_left = serializers.SerializerMethodField()
    proposal_id = serializers.SerializerMethodField()
    file_name = serializers.SerializerMethodField()

    class Meta:
        model = Rfp
        fields = [
            "id", "title", "file", "file_name", "status", "progress", "error", "summary", "issuer",
            "deadline", "detected_deadline", "days_left", "is_submitted", "page_count", "ocr_pages", "owner_name",
            "req_total", "req_mandatory", "avg_fit", "scoring_state", "proposal_id", "created_at",
            "ai_unavailable",
        ]
        read_only_fields = ["status", "progress", "error", "summary", "issuer", "page_count", "ocr_pages", "ai_unavailable", "detected_deadline"]
        extra_kwargs = {"title": {"required": False, "allow_blank": True}}

    def get_owner_name(self, obj):
        return display_name_in_workspace(obj.owner, obj.workspace)

    def get_req_total(self, obj):
        return getattr(obj, "req_total", None) if hasattr(obj, "req_total") else obj.requirements.exclude(category="Information").count()

    def get_req_mandatory(self, obj):
        return (
            getattr(obj, "req_mandatory", None)
            if hasattr(obj, "req_mandatory")
            else obj.requirements.filter(mandatory=True).exclude(category="Information").count()
        )

    def get_avg_fit(self, obj):
        value = getattr(obj, "avg_fit", None)
        return round(value) if value is not None else None

    def get_scoring_state(self, obj):
        if obj.error.startswith("Re-scoring did not complete"):
            return "failed"
        if obj.status in ("queued", "processing"):
            return "processing"
        if obj.status == "failed":
            return "failed"
        if obj.status == "ready":
            unscored_count = getattr(obj, "unscored_req_total", None)
            if unscored_count is None:
                unscored_count = obj.requirements.exclude(
                    category__in=["Information", "Submission rules"]
                ).filter(fit_score__isnull=True).count()
            if unscored_count:
                has_ready_passages = getattr(obj, "library_has_ready_passages", None)
                if has_ready_passages is None:
                    has_ready_passages = Chunk.objects.filter(
                        workspace_id=obj.workspace_id,
                        doc__workspace_id=obj.workspace_id,
                        doc__status="ready",
                    ).exists()
                return "failed" if has_ready_passages else "library_empty"
        return "ready" if obj.status == "ready" else "not_started"

    def get_days_left(self, obj):
        return (obj.deadline - timezone.localdate()).days if obj.deadline else None

    def get_proposal_id(self, obj):
        return obj.proposal.id if hasattr(obj, "proposal") else None

    def get_file_name(self, obj):
        return os.path.basename(obj.file.name) if obj.file else ""


class RfpDetailSerializer(RfpSerializer):
    text_preview = serializers.SerializerMethodField()

    class Meta(RfpSerializer.Meta):
        fields = RfpSerializer.Meta.fields + ["text_preview"]

    def get_text_preview(self, obj):
        return obj.extracted_text[:6000]


class RequirementSerializer(serializers.ModelSerializer):
    fit_state = serializers.SerializerMethodField()

    class Meta:
        model = Requirement
        fields = [
            "id", "order", "text", "category", "mandatory", "fit_score", "fit_reason",
            "fit_is_basic", "fit_is_unverified", "fit_evidence_quote", "fit_state",
            "matched_sources", "compliance_status", "notes",
        ]
        read_only_fields = [
            "order", "text", "category", "mandatory", "fit_score", "fit_is_basic",
            "fit_is_unverified", "fit_evidence_quote", "fit_reason", "matched_sources",
        ]

    def get_fit_state(self, obj):
        if obj.category in ("Information", "Submission rules"):
            return "not_applicable"
        if obj.rfp.error.startswith("Re-scoring did not complete"):
            return "scoring_failed"
        if obj.rfp.status in ("queued", "processing"):
            return "processing"
        has_ready_passages = self.context.get("library_has_ready_passages")
        if has_ready_passages is None:
            has_ready_passages = Chunk.objects.filter(
                workspace_id=obj.workspace_id,
                doc__workspace_id=obj.workspace_id,
                doc__status="ready",
            ).exists()
        if not has_ready_passages:
            return "library_empty"
        if obj.fit_score == 0 and obj.fit_reason.startswith("No relevant evidence"):
            return "no_evidence"
        if obj.fit_score is not None:
            return "scored"
        return "scoring_failed" if obj.rfp.status == "ready" else "not_scored"


class CapabilityDocSerializer(ValidatedUploadSerializerMixin, serializers.ModelSerializer):
    file = serializers.FileField(write_only=True)
    chunk_count = serializers.SerializerMethodField()
    file_name = serializers.SerializerMethodField()
    uploaded_by_name = serializers.SerializerMethodField()

    class Meta:
        model = CapabilityDoc
        fields = ["id", "title", "doc_type", "file", "file_name", "status", "progress", "error", "looks_like_rfp", "chunk_count", "created_at", "uploaded_by_name"]
        read_only_fields = ["status", "progress", "error", "looks_like_rfp"]
        extra_kwargs = {"title": {"required": False, "allow_blank": True}}

    def get_uploaded_by_name(self, obj):
        return display_name_in_workspace(obj.uploaded_by, obj.workspace)

    def get_chunk_count(self, obj):
        return obj.chunk_count if hasattr(obj, "chunk_count") else obj.chunks.count()

    def get_file_name(self, obj):
        return os.path.basename(obj.file.name) if obj.file else ""


class SectionSerializer(serializers.ModelSerializer):
    last_editor_name = serializers.SerializerMethodField()

    class Meta:
        model = ProposalSection
        fields = ["id", "order", "title", "content", "last_editor_name", "is_ai_draft", "updated_at"]
        read_only_fields = ["order", "title", "is_ai_draft", "updated_at"]

    def get_last_editor_name(self, obj):
        return display_name_in_workspace(obj.last_editor, obj.workspace)

    def update(self, instance, validated_data):
        instance.content = validated_data.get("content", instance.content)
        instance.updated_at = timezone.now()
        instance.last_editor = self.context["request"].user
        instance.is_ai_draft = False
        instance.save()
        return instance


class ProposalSerializer(serializers.ModelSerializer):
    sections = SectionSerializer(many=True, read_only=True)
    rfp_id = serializers.IntegerField(read_only=True)
    rfp_title = serializers.CharField(source="rfp.title", read_only=True)
    deadline = serializers.DateField(source="rfp.deadline", read_only=True)

    class Meta:
        model = Proposal
        fields = [
            "id", "title", "status", "progress", "error", "ai_unavailable", "claims_replaced",
            "rfp_id", "rfp_title", "deadline", "sections", "updated_at",
        ]




class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = ["id", "rfp", "message", "level", "read", "created_at"]
