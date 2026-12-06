import io
import os

from django.contrib.auth import get_user_model
from django.db.models import Avg, Count, Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import generics, status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from .models import CapabilityDoc, Notification, Proposal, ProposalSection, Requirement, Rfp
from .serializers import (
    CapabilityDocSerializer, NotificationSerializer, ProposalSerializer, RequirementSerializer,
    RfpDetailSerializer, RfpSerializer, SectionSerializer, display_name,
)
from .services.rag import retrieve
from .tasks import check_deadlines, draft_proposal, index_document, process_rfp, rescore_rfp

User = get_user_model()


def rfp_queryset():
    return Rfp.objects.select_related("owner", "proposal").annotate(
        req_total=Count("requirements"),
        req_mandatory=Count("requirements", filter=Q(requirements__mandatory=True)),
        avg_fit=Avg("requirements__fit_score"),
    )


# ---------------------------------------------------------------- auth
class RegisterView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        username = (request.data.get("username") or "").strip()
        password = request.data.get("password") or ""
        full_name = (request.data.get("full_name") or "").strip()
        if len(username) < 3 or len(password) < 6:
            return Response({"detail": "Username needs 3+ characters and password 6+ characters."}, status=400)
        if User.objects.filter(username__iexact=username).exists():
            return Response({"detail": "This username is already taken."}, status=400)
        user = User.objects.create_user(username=username, password=password, first_name=full_name)
        refresh = RefreshToken.for_user(user)
        return Response({"access": str(refresh.access_token), "refresh": str(refresh)}, status=201)


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def profile_data(self, user, request):
        recent_rfps = rfp_queryset().filter(owner=user).order_by("-created_at")[:5]
        return {
            "id": user.id,
            "username": user.username,
            "full_name": display_name(user),
            "date_joined": user.date_joined,
            "stats": {
                "rfps_uploaded": Rfp.objects.filter(owner=user).count(),
                "library_docs_uploaded": CapabilityDoc.objects.filter(uploaded_by=user).count(),
                "proposal_sections_edited": ProposalSection.objects.filter(last_editor=user).count(),
                "unread_reminders": Notification.objects.filter(user=user, read=False).count(),
            },
            "recent_rfps": RfpSerializer(recent_rfps, many=True, context={"request": request}).data,
        }

    def get(self, request):
        return Response(self.profile_data(request.user, request))

    def patch(self, request):
        full_name = request.data.get("full_name")
        if not isinstance(full_name, str) or not full_name.strip():
            return Response({"detail": "Full name cannot be empty."}, status=status.HTTP_400_BAD_REQUEST)
        full_name = full_name.strip()
        if len(full_name) > 150:
            return Response({"detail": "Full name must be 150 characters or fewer."}, status=status.HTTP_400_BAD_REQUEST)
        request.user.first_name = full_name
        request.user.save(update_fields=["first_name"])
        return Response(self.profile_data(request.user, request))


class PasswordChangeView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user
        current_password = request.data.get("current_password", "")
        new_password = request.data.get("new_password", "")
        confirm_password = request.data.get("confirm_password", "")

        if not isinstance(current_password, str) or not user.check_password(current_password):
            return Response({"detail": "Current password is incorrect."}, status=status.HTTP_400_BAD_REQUEST)
        if not isinstance(new_password, str) or len(new_password) < 6:
            return Response({"detail": "New password must be at least 6 characters."}, status=status.HTTP_400_BAD_REQUEST)
        if new_password != confirm_password:
            return Response({"detail": "New password and confirmation do not match."}, status=status.HTTP_400_BAD_REQUEST)

        user.set_password(new_password)
        user.save(update_fields=["password"])
        return Response({"detail": "Password changed successfully."})


# ---------------------------------------------------------------- dashboard
class DashboardView(APIView):
    def get(self, request):
        rfps = Rfp.objects.all()
        reqs = Requirement.objects.all()
        avg = reqs.aggregate(a=Avg("fit_score"))["a"]
        upcoming = rfp_queryset().filter(deadline__isnull=False, is_submitted=False).order_by("deadline")[:6]
        recent = rfp_queryset().order_by("-created_at")[:5]
        ctx = {"request": request}
        return Response(
            {
                "counts": {
                    "rfps": rfps.count(),
                    "in_progress": rfps.filter(status__in=["queued", "processing"]).count(),
                    "ready": rfps.filter(status="ready").count(),
                    "submitted": rfps.filter(is_submitted=True).count(),
                },
                "requirements": {
                    "total": reqs.count(),
                    "mandatory": reqs.filter(mandatory=True).count(),
                    "avg_fit": round(avg) if avg is not None else None,
                    "gaps": reqs.filter(fit_score__lt=40).count(),
                },
                "library_docs": CapabilityDoc.objects.filter(status="ready").count(),
                "upcoming": RfpSerializer(upcoming, many=True, context=ctx).data,
                "recent": RfpSerializer(recent, many=True, context=ctx).data,
            }
        )


# ---------------------------------------------------------------- RFPs
class RfpViewSet(viewsets.ModelViewSet):
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return rfp_queryset()

    def get_serializer_class(self):
        return RfpDetailSerializer if self.action == "retrieve" else RfpSerializer

    def perform_create(self, serializer):
        upload = self.request.FILES.get("file")
        title = serializer.validated_data.get("title") or (os.path.splitext(upload.name)[0] if upload else "Untitled RFP")
        rfp = serializer.save(owner=self.request.user, title=title, status="queued", progress="Waiting in queue")
        process_rfp.delay(rfp.id)
        check_deadlines.delay()

    def perform_update(self, serializer):
        old_deadline = serializer.instance.deadline
        rfp = serializer.save()
        if rfp.deadline != old_deadline:
            rfp.reminder_stage = 0
            rfp.save(update_fields=["reminder_stage"])
            check_deadlines.delay()

    @action(detail=True, methods=["get"])
    def requirements(self, request, pk=None):
        rfp = self.get_object()
        return Response(RequirementSerializer(rfp.requirements.all(), many=True).data)

    @action(detail=True, methods=["post"])
    def rescore(self, request, pk=None):
        rfp = self.get_object()
        if rfp.status in ("queued", "processing"):
            return Response({"detail": "This RFP is still being processed."}, status=400)
        rfp.status, rfp.progress = "processing", "Queued for re-scoring"
        rfp.save(update_fields=["status", "progress"])
        rescore_rfp.delay(rfp.id)
        return Response({"ok": True})

    @action(detail=True, methods=["post"])
    def reprocess(self, request, pk=None):
        rfp = self.get_object()
        rfp.status, rfp.progress, rfp.error = "queued", "Waiting in queue", ""
        rfp.save(update_fields=["status", "progress", "error"])
        process_rfp.delay(rfp.id)
        return Response({"ok": True})

    @action(detail=True, methods=["post"])
    def draft(self, request, pk=None):
        rfp = self.get_object()
        if rfp.status != "ready" or not rfp.requirements.exists():
            return Response({"detail": "Wait until the RFP is processed and has requirements."}, status=400)
        proposal, _ = Proposal.objects.get_or_create(rfp=rfp, defaults={"title": f"Proposal: {rfp.title}"})
        proposal.status, proposal.progress = "drafting", "Queued"
        proposal.save(update_fields=["status", "progress", "updated_at"])
        draft_proposal.delay(rfp.id)
        return Response({"proposal_id": proposal.id})


class RequirementUpdate(generics.UpdateAPIView):
    queryset = Requirement.objects.all()
    serializer_class = RequirementSerializer
    http_method_names = ["patch", "put"]


# ---------------------------------------------------------------- library (RAG)
class LibraryViewSet(viewsets.ModelViewSet):
    serializer_class = CapabilityDocSerializer
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    http_method_names = ["get", "post", "delete", "head", "options"]

    def get_queryset(self):
        return CapabilityDoc.objects.annotate(chunk_count=Count("chunks")).order_by("-created_at")

    def perform_create(self, serializer):
        upload = self.request.FILES.get("file")
        title = serializer.validated_data.get("title") or (os.path.splitext(upload.name)[0] if upload else "Document")
        doc = serializer.save(uploaded_by=self.request.user, title=title, status="queued", progress="Waiting in queue")
        index_document.delay(doc.id)

    @action(detail=False, methods=["get"])
    def search(self, request):
        query = request.query_params.get("q", "").strip()
        return Response(retrieve(query, k=5) if query else [])


# ---------------------------------------------------------------- proposals
class ProposalDetail(generics.RetrieveAPIView):
    queryset = Proposal.objects.select_related("rfp").prefetch_related("sections")
    serializer_class = ProposalSerializer


class SectionUpdate(generics.UpdateAPIView):
    queryset = ProposalSection.objects.all()
    serializer_class = SectionSerializer
    http_method_names = ["patch", "put"]


class ProposalExport(APIView):
    def get(self, request, pk):
        from docx import Document

        proposal = generics.get_object_or_404(Proposal, pk=pk)
        doc = Document()
        doc.add_heading(proposal.title, 0)
        for section in proposal.sections.all():
            doc.add_heading(section.title, 1)
            for line in section.content.splitlines():
                line = line.rstrip()
                if not line:
                    continue
                if line.lstrip().startswith(("- ", "* ")):
                    doc.add_paragraph(line.lstrip()[2:], style="List Bullet")
                else:
                    doc.add_paragraph(line)
        buffer = io.BytesIO()
        doc.save(buffer)
        response = HttpResponse(
            buffer.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        response["Content-Disposition"] = f'attachment; filename="proposal-{proposal.id}.docx"'
        return response


# ---------------------------------------------------------------- notifications
class NotificationList(APIView):
    def get(self, request):
        qs = Notification.objects.filter(user=request.user)
        return Response(
            {"unread": qs.filter(read=False).count(), "items": NotificationSerializer(qs[:30], many=True).data}
        )


class NotificationRead(APIView):
    def post(self, request):
        Notification.objects.filter(user=request.user, read=False).update(read=True)
        return Response({"ok": True})
