import io
import os

from django.contrib.auth import get_user_model
from django.conf import settings
from django.db import transaction
from django.db.models import Avg, Count, Exists, OuterRef, Q
from django.http import FileResponse, HttpResponse
from django.utils import timezone
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from rest_framework import generics, status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from .models import (
    CapabilityDoc, Chunk, Notification, Proposal, ProposalSection, Requirement, Rfp, Workspace,
    WorkspaceMembership, generate_invite_code, get_or_create_empty_owned_workspace, workspace_for,
)
from .consumers import workspace_user_group_name
from .serializers import (
    CapabilityDocSerializer, NotificationSerializer, ProposalSerializer, RequirementSerializer,
    RfpDetailSerializer, RfpSerializer, SectionSerializer, display_name,
)
from .services.documents import upload_looks_like_rfp
from .services.rag import retrieve
from .tasks import check_deadlines, draft_proposal, index_document, process_rfp, rescore_rfp

User = get_user_model()


def rfp_queryset(workspace):
    return Rfp.objects.filter(workspace=workspace).select_related("owner", "proposal").annotate(
        req_total=Count("requirements", filter=~Q(requirements__category="Information")),
        req_mandatory=Count("requirements", filter=Q(requirements__mandatory=True) & ~Q(requirements__category="Information")),
        unscored_req_total=Count(
            "requirements",
            filter=Q(requirements__fit_score__isnull=True)
            & ~Q(requirements__category__in=["Information", "Submission rules"]),
        ),
        library_has_ready_passages=Exists(
            Chunk.objects.filter(
                workspace_id=OuterRef("workspace_id"),
                doc__workspace_id=OuterRef("workspace_id"),
                doc__status="ready",
            )
        ),
        avg_fit=Avg(
            "requirements__fit_score",
            filter=~Q(requirements__category__in=["Information", "Submission rules"]),
        ),
    )


# ---------------------------------------------------------------- auth
class RegisterView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        if not settings.ALLOW_REGISTRATION:
            return Response({"detail": "Registration is disabled. Ask your administrator for an account."}, status=403)
        username = (request.data.get("username") or "").strip()
        password = request.data.get("password") or ""
        full_name = (request.data.get("full_name") or "").strip()
        company_name = (request.data.get("company_name") or "").strip()
        invite_code = (request.data.get("invite_code") or "").strip()
        if len(username) < 3 or len(password) < 6:
            return Response({"detail": "Username needs 3+ characters and password 6+ characters."}, status=400)
        if User.objects.filter(username__iexact=username).exists():
            return Response({"detail": "This username is already taken."}, status=400)
        if len(company_name) > 255:
            return Response({"detail": "Company or team name must be 255 characters or fewer."}, status=400)
        joined_workspace = None
        if invite_code:
            joined_workspace = Workspace.objects.filter(invite_code=invite_code).first()
            if joined_workspace is None:
                return Response({"detail": "That invite code is not valid. Check the code and try again."}, status=400)
        with transaction.atomic():
            user = User.objects.create_user(username=username, password=password, first_name=full_name)
            membership = WorkspaceMembership.objects.select_related("workspace").get(user=user)
            temporary_workspace = membership.workspace
            if joined_workspace:
                membership.workspace = joined_workspace
            else:
                membership.workspace.name = company_name or f"{full_name or username}'s workspace"
                membership.workspace.save(update_fields=["name"])
            membership.save(update_fields=["workspace"])
            if joined_workspace:
                temporary_workspace.delete()
        refresh = RefreshToken.for_user(user)
        return Response({"access": str(refresh.access_token), "refresh": str(refresh)}, status=201)


class AuthConfigView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({"allow_registration": settings.ALLOW_REGISTRATION})


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def profile_data(self, user, request):
        workspace = workspace_for(user)
        recent_rfps = rfp_queryset(workspace).order_by("-created_at")[:5]
        return {
            "id": user.id,
            "username": user.username,
            "full_name": display_name(user),
            "date_joined": user.date_joined,
            "workspace": {
                "id": workspace.id,
                "name": workspace.name,
                "invite_code": workspace.invite_code,
                "is_owner": workspace.owner_id == user.id,
                "members": [
                    {
                        "id": member.id,
                        "username": member.username,
                        "full_name": display_name(member),
                        "is_owner": member.id == workspace.owner_id,
                    }
                    for member in User.objects.filter(workspace_membership__workspace=workspace).order_by("username")
                ],
            },
            "stats": {
                "rfps_uploaded": Rfp.objects.filter(workspace=workspace, owner=user).count(),
                "library_docs_uploaded": CapabilityDoc.objects.filter(
                    workspace=workspace, uploaded_by=user
                ).count(),
                "proposal_sections_edited": ProposalSection.objects.filter(workspace=workspace, last_editor=user).count(),
                "unread_reminders": Notification.objects.filter(workspace=workspace, user=user, read=False).count(),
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


class WorkspaceView(APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request):
        name = request.data.get("name")
        if not isinstance(name, str) or not name.strip():
            return Response({"detail": "Workspace name cannot be empty."}, status=400)
        if len(name.strip()) > 255:
            return Response({"detail": "Workspace name must be 255 characters or fewer."}, status=400)
        workspace = workspace_for(request.user)
        workspace.name = name.strip()
        workspace.save(update_fields=["name"])
        return Response({"id": workspace.id, "name": workspace.name})

    def post(self, request):
        workspace = workspace_for(request.user)
        workspace.invite_code = generate_invite_code()
        workspace.save(update_fields=["invite_code"])
        return Response({"invite_code": workspace.invite_code})


def move_member_to_new_workspace(membership, workspace, notify_owner=False):
    user = membership.user
    name = display_name(user) or user.username
    new_workspace = get_or_create_empty_owned_workspace(user)
    Notification.objects.filter(user=user, workspace=workspace).delete()
    membership.workspace = new_workspace
    membership.save(update_fields=["workspace"])
    workspace.invite_code = generate_invite_code()
    workspace.save(update_fields=["invite_code"])
    if notify_owner:
        Notification.objects.create(
            user=workspace.owner,
            workspace=workspace,
            message=f"{name} left the workspace. Its invite code was changed.",
            level="info",
        )
    transaction.on_commit(
        lambda: async_to_sync(get_channel_layer().group_send)(
            workspace_user_group_name(workspace.id, user.id),
            {"type": "workspace.user_removed"},
        )
    )
    return new_workspace


class WorkspaceMemberView(APIView):
    permission_classes = [IsAuthenticated]

    def delete(self, request, user_id):
        workspace_id = workspace_for(request.user).id
        with transaction.atomic():
            workspace = Workspace.objects.select_for_update().get(pk=workspace_id)
            if workspace.owner_id != request.user.id:
                return Response({"detail": "Only the workspace owner can remove members."}, status=403)
            if workspace.owner_id == user_id:
                return Response({"detail": "The workspace owner cannot be removed."}, status=403)
            membership = (
                WorkspaceMembership.objects.select_for_update()
                .select_related("user")
                .filter(workspace=workspace, user_id=user_id)
                .first()
            )
            if membership is None:
                return Response({"detail": "That user is not a member of this workspace."}, status=404)
            moved_workspace = move_member_to_new_workspace(membership, workspace)
        return Response(
            {
                "detail": f"{display_name(membership.user)} was removed. The old invite code no longer works.",
                "workspace_name": moved_workspace.name,
            }
        )


class WorkspaceLeaveView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        workspace_id = workspace_for(request.user).id
        with transaction.atomic():
            workspace = Workspace.objects.select_for_update().select_related("owner").get(pk=workspace_id)
            if workspace.owner_id == request.user.id:
                return Response(
                    {"detail": "The owner cannot leave. Transfer ownership first, or keep the workspace."},
                    status=403,
                )
            membership = (
                WorkspaceMembership.objects.select_for_update()
                .select_related("user")
                .filter(workspace=workspace, user=request.user)
                .first()
            )
            if membership is None:
                return Response({"detail": "You are not a member of this workspace."}, status=404)
            moved_workspace = move_member_to_new_workspace(membership, workspace, notify_owner=True)
        return Response(
            {
                "detail": "You left the workspace. Its invite code was changed.",
                "workspace_name": moved_workspace.name,
            }
        )


class WorkspaceTransferView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        target_id = request.data.get("user_id")
        if not isinstance(target_id, int):
            return Response({"detail": "Choose a workspace member to make owner."}, status=400)
        workspace_id = workspace_for(request.user).id
        with transaction.atomic():
            workspace = Workspace.objects.select_for_update().get(pk=workspace_id)
            if workspace.owner_id != request.user.id:
                return Response({"detail": "Only the workspace owner can transfer ownership."}, status=403)
            if target_id == workspace.owner_id:
                return Response({"detail": "Choose another member to transfer ownership to."}, status=400)
            if not WorkspaceMembership.objects.filter(workspace=workspace, user_id=target_id).exists():
                return Response({"detail": "That user is not a member of this workspace."}, status=404)
            workspace.owner_id = target_id
            workspace.save(update_fields=["owner"])
        return Response({"detail": "Workspace ownership transferred."})


# ---------------------------------------------------------------- dashboard
class DashboardView(APIView):
    def get(self, request):
        workspace = workspace_for(request.user)
        rfps = Rfp.objects.filter(workspace=workspace)
        reqs = Requirement.objects.filter(workspace=workspace)
        actionable_reqs = reqs.exclude(category="Information")
        scored_reqs = actionable_reqs.exclude(category="Submission rules")
        avg = scored_reqs.exclude(fit_score__isnull=True).aggregate(a=Avg("fit_score"))["a"]
        upcoming = rfp_queryset(workspace).filter(deadline__isnull=False, is_submitted=False).order_by("deadline")[:6]
        recent = rfp_queryset(workspace).order_by("-created_at")[:5]
        library_count = CapabilityDoc.objects.filter(workspace=workspace).count()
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
                    "total": actionable_reqs.count(),
                    "mandatory": actionable_reqs.filter(mandatory=True).count(),
                    "avg_fit": round(avg) if avg is not None else None,
                    "gaps": scored_reqs.filter(fit_score__lt=40).count(),
                },
                "library_docs": CapabilityDoc.objects.filter(workspace=workspace, status="ready").count(),
                "upcoming": RfpSerializer(upcoming, many=True, context=ctx).data,
                "recent": RfpSerializer(recent, many=True, context=ctx).data,
                "get_started": {
                    "library": library_count > 0,
                    "rfp": rfps.exists(),
                    "proposal": Proposal.objects.filter(workspace=workspace, status="ready").exists(),
                    "ready_rfp_id": rfps.filter(status="ready").values_list("id", flat=True).first(),
                },
            }
        )


# ---------------------------------------------------------------- RFPs
class RfpViewSet(viewsets.ModelViewSet):
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return rfp_queryset(workspace_for(self.request.user))

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        if request.method in ("GET", "HEAD"):
            response["Cache-Control"] = "no-store"
        return response

    def get_serializer_class(self):
        return RfpDetailSerializer if self.action == "retrieve" else RfpSerializer

    def perform_create(self, serializer):
        upload = self.request.FILES.get("file")
        title = serializer.validated_data.get("title") or (os.path.splitext(upload.name)[0] if upload else "Untitled RFP")
        rfp = serializer.save(
            owner=self.request.user,
            workspace=workspace_for(self.request.user),
            title=title,
            status="queued",
            progress="Waiting in queue",
        )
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
        library_has_ready_passages = Chunk.objects.filter(
            workspace_id=rfp.workspace_id,
            doc__workspace_id=rfp.workspace_id,
            doc__status="ready",
        ).exists()
        return Response(
            RequirementSerializer(
                rfp.requirements.select_related("rfp").all(),
                many=True,
                context={"library_has_ready_passages": library_has_ready_passages},
            ).data
        )

    @action(detail=True, methods=["post"])
    def rescore(self, request, pk=None):
        rfp = self.get_object()
        if rfp.status in ("queued", "processing"):
            return Response({"detail": "This RFP is still being processed."}, status=400)
        rfp.status, rfp.progress, rfp.error = "processing", "Queued for re-scoring", ""
        rfp.save(update_fields=["status", "progress", "error"])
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
        proposal, _ = Proposal.objects.get_or_create(
            rfp=rfp,
            defaults={"workspace_id": rfp.workspace_id, "title": f"Proposal: {rfp.title}"},
        )
        proposal.status, proposal.progress = "drafting", "Queued"
        proposal.save(update_fields=["status", "progress", "updated_at"])
        draft_proposal.delay(rfp.id)
        return Response({"proposal_id": proposal.id})


class RequirementUpdate(generics.UpdateAPIView):
    serializer_class = RequirementSerializer
    http_method_names = ["patch", "put"]

    def get_queryset(self):
        return Requirement.objects.filter(workspace=workspace_for(self.request.user)).select_related("rfp")


# ---------------------------------------------------------------- library (RAG)
class LibraryViewSet(viewsets.ModelViewSet):
    serializer_class = CapabilityDocSerializer
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    http_method_names = ["get", "post", "delete", "head", "options"]

    def get_queryset(self):
        return CapabilityDoc.objects.filter(workspace=workspace_for(self.request.user)).annotate(
            chunk_count=Count("chunks")
        ).order_by("-created_at")

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        upload = serializer.validated_data.get("file")
        looks_like_rfp = upload_looks_like_rfp(upload) if upload else False
        confirmed = str(request.data.get("confirm_rfp", "")).lower() in {"1", "true", "yes", "on"}
        if looks_like_rfp and not confirmed:
            return Response(
                {
                    "detail": "This looks like a client RFP. RFPs go to the RFPs page, not the Capability library. Upload it there instead",
                    "looks_like_rfp": True,
                },
                status=status.HTTP_409_CONFLICT,
            )
        self.perform_create(serializer, looks_like_rfp=looks_like_rfp)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    def perform_create(self, serializer, looks_like_rfp=False):
        upload = self.request.FILES.get("file")
        title = serializer.validated_data.get("title") or (os.path.splitext(upload.name)[0] if upload else "Document")
        doc = serializer.save(
            uploaded_by=self.request.user,
            workspace=workspace_for(self.request.user),
            title=title,
            status="queued",
            progress="Waiting in queue",
            looks_like_rfp=looks_like_rfp,
        )
        index_document.delay(doc.id)

    @action(detail=False, methods=["get"])
    def search(self, request):
        query = request.query_params.get("q", "").strip()
        return Response(retrieve(query, k=5, workspace_id=workspace_for(request.user).id) if query else [])


# ---------------------------------------------------------------- proposals
class ProposalDetail(generics.RetrieveAPIView):
    serializer_class = ProposalSerializer

    def get_queryset(self):
        return Proposal.objects.filter(workspace=workspace_for(self.request.user)).select_related(
            "rfp"
        ).prefetch_related("sections")


class SectionUpdate(generics.UpdateAPIView):
    serializer_class = SectionSerializer
    http_method_names = ["patch", "put"]

    def get_queryset(self):
        return ProposalSection.objects.filter(workspace=workspace_for(self.request.user))


class ProposalExport(APIView):
    def get(self, request, pk):
        from docx import Document

        proposal = generics.get_object_or_404(
            Proposal.objects.filter(workspace=workspace_for(request.user)), pk=pk
        )
        doc = Document()
        doc.add_heading(proposal.title, 0)
        from .services.drafting import proposal_open_items

        sections = list(proposal.sections.all())
        for section in sections:
            doc.add_heading(section.title, 1)
            for line in section.content.splitlines():
                line = line.rstrip()
                if not line:
                    continue
                if line.lstrip().startswith(("- ", "* ")):
                    doc.add_paragraph(line.lstrip()[2:], style="List Bullet")
                else:
                    doc.add_paragraph(line)
        open_items = proposal_open_items(sections)
        if open_items:
            doc.add_heading("Open items", 1)
            for item, titles in open_items.values():
                doc.add_paragraph(f"{item} ({', '.join(titles)})", style="List Bullet")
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
        qs = Notification.objects.filter(user=request.user, workspace=workspace_for(request.user))
        return Response(
            {"unread": qs.filter(read=False).count(), "items": NotificationSerializer(qs[:30], many=True).data}
        )


class NotificationRead(APIView):
    def post(self, request):
        Notification.objects.filter(
            user=request.user, workspace=workspace_for(request.user), read=False
        ).update(read=True)
        return Response({"ok": True})


class RfpFileDownload(APIView):
    def get(self, request, pk):
        rfp = generics.get_object_or_404(Rfp.objects.filter(workspace=workspace_for(request.user)), pk=pk)
        title = os.path.basename((rfp.title or "rfp").replace("\\", "/"))
        filename = f"{title}{os.path.splitext(rfp.file.name)[1]}"
        return FileResponse(rfp.file.open("rb"), as_attachment=True, filename=filename)


class LibraryFileDownload(APIView):
    def get(self, request, pk):
        doc = generics.get_object_or_404(
            CapabilityDoc.objects.filter(workspace=workspace_for(request.user)), pk=pk
        )
        title = os.path.basename((doc.title or "document").replace("\\", "/"))
        filename = f"{title}{os.path.splitext(doc.file.name)[1]}"
        return FileResponse(doc.file.open("rb"), as_attachment=True, filename=filename)
