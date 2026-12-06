import asyncio
import io
import os
import re
import tempfile
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connections
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import path
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from asgiref.sync import async_to_sync, sync_to_async
from rest_framework.test import APIRequestFactory
from rest_framework import status
from django.core.files.uploadedfile import SimpleUploadedFile

from .services.analysis import SYSTEM_META, SYSTEM_REQ, _clean_llm, _heuristic
from .services.documents import looks_like_rfp_text
from .services.drafting import remove_citation_markers
from .services.rag import SCORE_SYSTEM, index_document, score_requirements
from .consumers import ProposalConsumer
from .models import (
    CapabilityDoc, Notification, Proposal, ProposalSection, Requirement, Rfp,
    Workspace, WorkspaceMembership, workspace_for,
)
from .serializers import RfpSerializer
from .tasks import process_rfp
from .views import RegisterView, RfpViewSet


class RequirementExtractionTests(SimpleTestCase):
    def test_draft_removes_citations_without_changing_confirmation_notes(self):
        text = "Evidence [1] supports this [2, 3] [Source]. [To be confirmed: add audited figure]."

        self.assertEqual(
            remove_citation_markers(text),
            "Evidence supports this. [To be confirmed: add audited figure].",
        )

    def test_rule_fallback_joins_wrapped_obligations_and_ignores_context(self):
        excerpt = (
            "Proposal Format and Submission\n"
            "The hospital invites vendors to submit proposals for a new patient portal.\n"
            "The supplier\n"
            "shall provide support for at least 500 users.\n"
            "Vendors should\n"
            "include ISO certification in their response."
        )

        requirements = _heuristic(excerpt)

        self.assertEqual(len(requirements), 2)
        self.assertIn("The supplier shall provide support for at least 500 users.", requirements[0]["text"])
        self.assertTrue(all("hospital invites" not in item["text"].lower() for item in requirements))

    def test_non_obligation_from_ai_is_information(self):
        items = _clean_llm([{"text": "The hospital invites vendors to submit proposals.", "category": "Submission"}])

        self.assertEqual(items[0]["category"], "Information")
        self.assertFalse(items[0]["mandatory"])

    @patch("tenders.services.rag.llm.ask_json")
    @patch("tenders.services.rag.Requirement.objects.bulk_update")
    def test_information_is_never_sent_for_scoring(self, bulk_update, ask_json):
        requirement = SimpleNamespace(
            id=1,
            category="Information",
            fit_score=65,
            fit_is_basic=True,
            fit_reason="Old score",
            matched_sources=[{"doc": "Old evidence"}],
        )
        rfp = SimpleNamespace(workspace_id=1, requirements=SimpleNamespace(all=lambda: [requirement]))

        score_requirements(rfp)

        self.assertIsNone(requirement.fit_score)
        self.assertFalse(requirement.fit_is_basic)
        self.assertEqual(requirement.matched_sources, [])
        ask_json.assert_not_called()
        bulk_update.assert_called_once()

    @patch("tenders.services.rag.Chunk.objects.filter", side_effect=RuntimeError("index unavailable"))
    @patch("tenders.services.rag.Requirement.objects.bulk_update")
    def test_failed_scoring_run_does_not_save_replacement_scores(self, bulk_update, _chunks):
        requirement = SimpleNamespace(
            id=1,
            category="Technical",
            text="The supplier must provide support.",
            fit_score=82,
            fit_is_basic=False,
        )
        rfp = SimpleNamespace(workspace_id=1, requirements=SimpleNamespace(all=lambda: [requirement]))

        with self.assertRaises(RuntimeError):
            score_requirements(rfp)

        self.assertEqual(requirement.fit_score, 82)
        bulk_update.assert_not_called()

    @patch("tenders.services.rag._api_mode", return_value=False)
    @patch("tenders.services.rag.llm.enabled", return_value=False)
    @patch("tenders.services.rag.retrieve")
    @patch("tenders.services.rag.Chunk.objects.filter")
    @patch("tenders.services.rag.Requirement.objects.bulk_update")
    def test_basic_matching_is_marked_as_fallback(
        self, bulk_update, chunk_filter, retrieve, _llm_enabled, _api_mode
    ):
        chunk_filter.return_value.exists.return_value = True
        retrieve.return_value = [
            {"doc_id": 1, "doc_title": "Company profile", "similarity": 0.6, "content": "Evidence"}
        ]
        requirement = SimpleNamespace(
            id=1,
            category="Technical",
            text="The supplier must provide support.",
        )
        rfp = SimpleNamespace(workspace_id=1, requirements=SimpleNamespace(all=lambda: [requirement]))

        used_basic_matching = score_requirements(rfp)

        self.assertTrue(used_basic_matching)
        self.assertTrue(requirement.fit_is_basic)
        self.assertIsNotNone(requirement.fit_score)
        bulk_update.assert_called_once()


class UploadAndRegistrationTests(SimpleTestCase):
    def test_rfp_detector_flags_repeated_bidder_obligations(self):
        text = (
            "Bidders must observe the submission deadline. "
            "Bidders shall submit the response. "
            "Bidders shall submit pricing. "
            "Bidders shall submit their technical proposal."
        )

        self.assertTrue(looks_like_rfp_text(text))
        self.assertFalse(looks_like_rfp_text("Our company provides services to public sector clients."))

    def test_upload_rejects_unsupported_extension(self):
        serializer = RfpSerializer(data={"file": SimpleUploadedFile("tender.md", b"content")})

        self.assertFalse(serializer.is_valid())
        self.assertIn("Choose a PDF", str(serializer.errors["file"]))

    @override_settings(ALLOW_REGISTRATION=False)
    def test_registration_endpoint_refuses_new_accounts_when_disabled(self):
        request = APIRequestFactory().post(
            "/api/auth/register/",
            {"username": "new-user", "password": "valid-password"},
            format="json",
        )

        response = RegisterView.as_view()(request)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn("administrator", response.data["detail"])


@contextmanager
def eager_celery_tasks():
    app = process_rfp.app
    was_eager = app.conf.task_always_eager
    app.conf.task_always_eager = True
    try:
        yield
    finally:
        app.conf.task_always_eager = was_eager


@override_settings(LLM_PROVIDER="openai")
class RfpProcessingTaskTests(TestCase):
    rfp_text = (
        "The supplier must provide technical support for the proposed platform. "
        "Proposals must be submitted by the stated deadline. The buyer is seeking a secure service."
    )
    evidence_text = (
        "Our company provides technical support for enterprise platforms, including implementation, "
        "maintenance, and responsive assistance for customer teams."
    )

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="processing-user", password="valid-password")
        self.workspace = workspace_for(self.user)

    def ask_ai(self, system, prompt):
        if system == SYSTEM_META:
            return {"summary": "A platform procurement.", "issuer": "Test Buyer", "deadline": None}
        if system == SYSTEM_REQ:
            return [{
                "text": "The supplier must provide technical support for the proposed platform.",
                "category": "Technical",
                "mandatory": True,
            }]
        if system == SCORE_SYSTEM:
            match = re.search(r"### id=(\d+)", prompt)
            return [{"id": int(match.group(1)), "score": 86, "reason": "Company evidence confirms support."}]
        self.fail(f"Unexpected AI prompt: {system}")

    def create_rfp(self, filename="test-rfp.txt"):
        return Rfp.objects.create(
            owner=self.user,
            workspace=self.workspace,
            title="Test RFP",
            file=SimpleUploadedFile(filename, self.rfp_text.encode()),
            status="queued",
        )

    @contextmanager
    def processing_environment(self):
        with tempfile.TemporaryDirectory() as media_root, \
                override_settings(MEDIA_ROOT=media_root), \
                patch.dict(os.environ, {"EMBEDDING_BACKEND": "hash"}), \
                patch("tenders.services.llm.ask_json", side_effect=self.ask_ai), \
                eager_celery_tasks():
            yield

    def create_library_doc(self):
        doc = CapabilityDoc.objects.create(
            uploaded_by=self.user,
            workspace=self.workspace,
            title="Company capabilities",
            file=SimpleUploadedFile("capabilities.txt", self.evidence_text.encode()),
            status="processing",
        )
        index_document(doc)
        doc.status = "ready"
        doc.save(update_fields=["status"])

    def test_processing_empty_workspace_library_finishes_ready_with_unscored_requirements(self):
        with self.processing_environment():
            rfp = self.create_rfp()
            process_rfp(rfp.id)

        rfp.refresh_from_db()
        requirement = rfp.requirements.get()
        self.assertEqual(rfp.status, "ready")
        self.assertEqual(requirement.workspace_id, self.workspace.id)
        self.assertIsNone(requirement.fit_score)
        self.assertEqual(
            requirement.fit_reason,
            "Capability library is empty. Upload company documents in the Library, then re-score.",
        )

    def test_processing_with_library_creates_scored_requirements_in_workspace(self):
        with self.processing_environment():
            self.create_library_doc()
            rfp = self.create_rfp()
            process_rfp(rfp.id)

        rfp.refresh_from_db()
        requirement = rfp.requirements.get()
        passage = rfp.workspace.chunks.get()
        self.assertEqual(rfp.status, "ready")
        self.assertEqual(requirement.workspace_id, self.workspace.id)
        self.assertEqual(passage.workspace_id, self.workspace.id)
        self.assertEqual(requirement.fit_score, 86)

    def test_reprocess_endpoint_recovers_a_failed_rfp(self):
        from rest_framework.test import force_authenticate

        with self.processing_environment():
            rfp = self.create_rfp()
            rfp.status = "failed"
            rfp.error = "Temporary processing failure."
            rfp.save(update_fields=["status", "error"])
            request = APIRequestFactory().post(f"/api/rfps/{rfp.id}/reprocess/", {}, format="json")
            force_authenticate(request, user=self.user)
            view = RfpViewSet.as_view({"post": "reprocess"})
            response = view(request, pk=rfp.id)

        rfp.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(rfp.status, "ready")
        self.assertEqual(rfp.requirements.get().workspace_id, self.workspace.id)


@override_settings(ALLOW_REGISTRATION=True)
class WorkspaceIsolationTests(TestCase):
    def setUp(self):
        from rest_framework.test import APIClient

        User = get_user_model()
        self.user_a = User.objects.create_user(username="workspace-a", password="valid-password")
        self.user_b = User.objects.create_user(username="workspace-b", password="valid-password")
        self.workspace_a = workspace_for(self.user_a)
        self.workspace_b = workspace_for(self.user_b)
        self.client_a = APIClient()
        self.client_a.force_authenticate(self.user_a)
        self.client_b = APIClient()
        self.client_b.force_authenticate(self.user_b)
        self.rfp_a = Rfp.objects.create(
            owner=self.user_a, workspace=self.workspace_a, title="RFP A", file="rfps/a.pdf", status="ready"
        )
        self.rfp_b = Rfp.objects.create(
            owner=self.user_b, workspace=self.workspace_b, title="RFP B", file="rfps/b.pdf", status="ready"
        )
        Requirement.objects.create(
            rfp=self.rfp_a, workspace=self.workspace_a, text="Must have A", category="Technical"
        )
        Requirement.objects.create(
            rfp=self.rfp_b, workspace=self.workspace_b, text="Must have B", category="Technical"
        )
        self.doc_a = CapabilityDoc.objects.create(
            uploaded_by=self.user_a, workspace=self.workspace_a, title="Library A", file="library/a.pdf",
            status="ready"
        )
        self.doc_b = CapabilityDoc.objects.create(
            uploaded_by=self.user_b, workspace=self.workspace_b, title="Library B", file="library/b.pdf",
            status="ready"
        )
        self.proposal_a = Proposal.objects.create(
            rfp=self.rfp_a, workspace=self.workspace_a, title="Proposal A", status="ready"
        )
        self.proposal_b = Proposal.objects.create(
            rfp=self.rfp_b, workspace=self.workspace_b, title="Proposal B", status="ready"
        )
        self.section_b = ProposalSection.objects.create(
            proposal=self.proposal_b,
            workspace=self.workspace_b,
            order=0,
            title="Summary",
            content="Private section",
        )
        Notification.objects.create(
            user=self.user_a, workspace=self.workspace_a, rfp=self.rfp_a, message="Reminder A"
        )
        Notification.objects.create(
            user=self.user_b, workspace=self.workspace_b, rfp=self.rfp_b, message="Reminder B"
        )

    def test_workspace_lists_dashboard_and_notifications_are_isolated(self):
        rfps = self.client_a.get("/api/rfps/")
        library = self.client_a.get("/api/library/")
        dashboard = self.client_a.get("/api/dashboard/")
        notifications = self.client_a.get("/api/notifications/")

        self.assertEqual([item["title"] for item in rfps.data], ["RFP A"])
        self.assertEqual([item["title"] for item in library.data], ["Library A"])
        self.assertEqual(dashboard.data["counts"]["rfps"], 1)
        self.assertEqual(dashboard.data["library_docs"], 1)
        self.assertEqual([item["message"] for item in notifications.data["items"]], ["Reminder A"])

        rfps_b = self.client_b.get("/api/rfps/")
        library_b = self.client_b.get("/api/library/")
        dashboard_b = self.client_b.get("/api/dashboard/")
        notifications_b = self.client_b.get("/api/notifications/")
        self.assertEqual([item["title"] for item in rfps_b.data], ["RFP B"])
        self.assertEqual([item["title"] for item in library_b.data], ["Library B"])
        self.assertEqual(dashboard_b.data["counts"]["rfps"], 1)
        self.assertEqual(dashboard_b.data["library_docs"], 1)
        self.assertEqual([item["message"] for item in notifications_b.data["items"]], ["Reminder B"])

    def test_foreign_workspace_objects_files_and_exports_return_404(self):
        requests = [
            ("get", f"/api/rfps/{self.rfp_b.id}/"),
            ("get", f"/api/rfps/{self.rfp_b.id}/requirements/"),
            ("post", f"/api/rfps/{self.rfp_b.id}/rescore/"),
            ("post", f"/api/rfps/{self.rfp_b.id}/reprocess/"),
            ("post", f"/api/rfps/{self.rfp_b.id}/draft/"),
            ("patch", f"/api/rfps/{self.rfp_b.id}/"),
            ("patch", f"/api/requirements/{self.rfp_b.requirements.first().id}/"),
            ("get", f"/api/rfps/{self.rfp_b.id}/file/"),
            ("get", f"/api/library/{self.doc_b.id}/"),
            ("delete", f"/api/library/{self.doc_b.id}/"),
            ("get", f"/api/library/{self.doc_b.id}/file/"),
            ("get", f"/api/proposals/{self.proposal_b.id}/"),
            ("get", f"/api/proposals/{self.proposal_b.id}/export/"),
            ("patch", f"/api/sections/{self.section_b.id}/"),
        ]
        for method, endpoint in requests:
            with self.subTest(endpoint=endpoint):
                response = getattr(self.client_a, method)(endpoint, {"notes": "attempt"})
                self.assertEqual(response.status_code, 404)

    @patch("tenders.views.retrieve")
    def test_library_search_uses_only_current_workspace_and_signup_can_join(self, retrieve):
        retrieve.return_value = [{"content": "Workspace A evidence"}]
        result = self.client_a.get("/api/library/search/?q=evidence")
        self.assertEqual(result.data[0]["content"], "Workspace A evidence")
        retrieve.assert_called_once_with("evidence", k=5, workspace_id=self.workspace_a.id)

        response = self.client_a.post(
            "/api/auth/register/",
            {"username": "new-joiner", "password": "valid-password", "full_name": "New Joiner",
             "invite_code": self.workspace_a.invite_code},
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        joined = get_user_model().objects.get(username="new-joiner")
        self.assertEqual(workspace_for(joined), self.workspace_a)
        self.assertEqual(Rfp.objects.filter(workspace=workspace_for(joined)).count(), 1)

    @patch("tenders.services.rag.embed", return_value=[0.0] * 384)
    def test_rag_query_filters_passages_by_workspace(self, _embed):
        from .services.rag import retrieve
        from unittest.mock import MagicMock, patch

        queryset = MagicMock()
        queryset.select_related.return_value = queryset
        queryset.filter.return_value = queryset
        queryset.annotate.return_value = queryset
        queryset.order_by.return_value = []
        with patch("tenders.services.rag.Chunk.objects.filter", return_value=queryset) as chunk_filter:
            self.assertEqual(retrieve("private evidence", workspace_id=self.workspace_a.id), [])
        chunk_filter.assert_called_once_with(
            workspace_id=self.workspace_a.id,
            doc__workspace_id=self.workspace_a.id,
            doc__status="ready",
        )

    def test_signup_creates_an_empty_workspace_and_websocket_rejects_foreign_user(self):
        response = self.client_a.post(
            "/api/auth/register/",
            {"username": "new-team", "password": "valid-password", "full_name": "New Team",
             "company_name": "New Client Team"},
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        created = get_user_model().objects.get(username="new-team")
        new_workspace = workspace_for(created)
        self.assertEqual(new_workspace.name, "New Client Team")
        self.assertFalse(Rfp.objects.filter(workspace=new_workspace).exists())
        self.assertFalse(CapabilityDoc.objects.filter(workspace=new_workspace).exists())

        app = URLRouter([path("ws/proposals/<int:proposal_id>/", ProposalConsumer.as_asgi())])
        communicator = WebsocketCommunicator(app, f"/ws/proposals/{self.proposal_b.id}/")
        communicator.scope["user"] = self.user_a
        connected, _ = async_to_sync(communicator.connect)()
        self.assertFalse(connected)

    def test_registration_rejects_an_invalid_invite_code(self):
        response = self.client_a.post(
            "/api/auth/register/",
            {"username": "bad-invite", "password": "valid-password", "invite_code": "not-a-valid-code"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("invite code", response.data["detail"].lower())
        self.assertFalse(get_user_model().objects.filter(username="bad-invite").exists())


@override_settings(ALLOW_REGISTRATION=True)
class WorkspaceMemberAccessTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(
            username="workspace-owner", password="valid-password", first_name="Owner Person"
        )
        self.member = User.objects.create_user(
            username="workspace-member", password="valid-password", first_name="Member Person"
        )
        self.foreign_user = User.objects.create_user(
            username="foreign-member", password="valid-password", first_name="Foreign Person"
        )
        self.workspace = workspace_for(self.owner)
        member_workspace = workspace_for(self.member)
        membership = self.member.workspace_membership
        membership.workspace = self.workspace
        membership.save(update_fields=["workspace"])
        member_workspace.delete()
        self.member = User.objects.get(pk=self.member.pk)
        self.old_invite_code = self.workspace.invite_code

        self.rfp = Rfp.objects.create(
            owner=self.member,
            workspace=self.workspace,
            title="Member RFP",
            file="rfps/member.pdf",
            status="ready",
        )
        self.doc = CapabilityDoc.objects.create(
            uploaded_by=self.member,
            workspace=self.workspace,
            title="Member library document",
            file="library/member.pdf",
            status="ready",
        )
        self.proposal = Proposal.objects.create(
            rfp=self.rfp, workspace=self.workspace, title="Member proposal", status="ready"
        )
        self.section = ProposalSection.objects.create(
            proposal=self.proposal,
            workspace=self.workspace,
            order=0,
            title="Summary",
            content="Member's past work",
            last_editor=self.member,
        )
        Notification.objects.create(
            user=self.member, workspace=self.workspace, rfp=self.rfp, message="Member reminder"
        )

    def client_for(self, user_id):
        from rest_framework.test import APIClient

        client = APIClient()
        client.force_authenticate(get_user_model().objects.get(pk=user_id))
        return client

    def remove_member(self):
        response = self.client_for(self.owner.id).delete(
            f"/api/auth/workspace/members/{self.member.id}/"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return get_user_model().objects.get(pk=self.member.id)

    def test_removal_reuses_existing_empty_workspace_owned_by_member(self):
        owned_workspace = Workspace.objects.create(
            name="Member's existing workspace", owner=self.member
        )

        response = self.client_for(self.owner.id).delete(
            f"/api/auth/workspace/members/{self.member.id}/"
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        member = get_user_model().objects.get(pk=self.member.id)
        self.assertEqual(workspace_for(member), owned_workspace)
        self.assertEqual(owned_workspace.owner_id, member.id)
        self.assertTrue(
            WorkspaceMembership.objects.filter(user=member, workspace=owned_workspace).exists()
        )
        member_ids = {
            entry["id"]
            for entry in self.client_for(self.owner.id).get("/api/auth/me/").data["workspace"]["members"]
        }
        self.assertNotIn(member.id, member_ids)

    def test_leave_reuses_existing_empty_workspace_owned_by_member(self):
        owned_workspace = Workspace.objects.create(
            name="Member's existing workspace", owner=self.member
        )

        response = self.client_for(self.member.id).post("/api/auth/workspace/leave/", {}, format="json")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        member = get_user_model().objects.get(pk=self.member.id)
        self.assertEqual(workspace_for(member), owned_workspace)
        self.assertTrue(
            WorkspaceMembership.objects.filter(user=member, workspace=owned_workspace).exists()
        )

    def test_move_user_without_target_reuses_existing_empty_owned_workspace(self):
        owned_workspace = Workspace.objects.create(
            name="Member's existing workspace", owner=self.member
        )
        output = io.StringIO()

        call_command("move_user", self.member.username, stdout=output)

        member = get_user_model().objects.get(pk=self.member.id)
        self.assertEqual(workspace_for(member), owned_workspace)
        self.assertTrue(
            WorkspaceMembership.objects.filter(user=member, workspace=owned_workspace).exists()
        )
        self.assertIn(owned_workspace.name, output.getvalue())

    def test_move_user_named_targets_still_work(self):
        output = io.StringIO()
        call_command(
            "move_user",
            self.foreign_user.username,
            "--new-workspace",
            "Named command workspace",
            stdout=output,
        )
        named_workspace = workspace_for(get_user_model().objects.get(pk=self.foreign_user.id))
        self.assertEqual(named_workspace.name, "Named command workspace")

        output = io.StringIO()
        call_command(
            "move_user",
            self.foreign_user.username,
            "--workspace",
            self.workspace.name,
            stdout=output,
        )
        self.assertEqual(
            workspace_for(get_user_model().objects.get(pk=self.foreign_user.id)), self.workspace
        )

    def test_removed_member_profile_shows_only_empty_current_workspace(self):
        member = self.remove_member()

        response = self.client_for(member.id).get("/api/auth/me/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data["stats"],
            {
                "rfps_uploaded": 0,
                "library_docs_uploaded": 0,
                "proposal_sections_edited": 0,
                "unread_reminders": 0,
            },
        )
        self.assertEqual(response.data["recent_rfps"], [])

    def test_profile_recent_rfps_never_includes_another_workspace(self):
        foreign_workspace = workspace_for(self.foreign_user)
        foreign_rfp = Rfp.objects.create(
            owner=self.foreign_user,
            workspace=foreign_workspace,
            title="Confidential foreign workspace RFP",
            file="rfps/foreign.pdf",
            status="ready",
        )

        response = self.client_for(self.member.id).get("/api/auth/me/")
        recent_rfps = response.data["recent_rfps"]

        self.assertNotIn(foreign_rfp.id, [rfp["id"] for rfp in recent_rfps])
        self.assertNotIn("Confidential foreign workspace RFP", str(response.data))

    def test_profile_unread_reminders_are_scoped_to_current_workspace(self):
        member = self.remove_member()
        workspace = workspace_for(member)
        Notification.objects.create(user=member, workspace=workspace, message="Current unread")
        Notification.objects.create(
            user=member, workspace=workspace, message="Current read", read=True
        )
        Notification.objects.create(
            user=member, workspace=self.workspace, message="Old workspace unread"
        )

        response = self.client_for(member.id).get("/api/auth/me/")

        self.assertEqual(response.data["stats"]["unread_reminders"], 1)

    def test_owner_removal_moves_member_and_preserves_old_workspace_history(self):
        response = self.client_for(self.owner.id).delete(
            f"/api/auth/workspace/members/{self.member.id}/"
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("old invite code no longer works", response.data["detail"])
        self.workspace.refresh_from_db()
        removed = get_user_model().objects.get(pk=self.member.id)
        new_workspace = workspace_for(removed)
        self.assertNotEqual(new_workspace, self.workspace)
        self.assertEqual(new_workspace.owner_id, removed.id)
        self.assertEqual(new_workspace.name, "Member Person's workspace")
        self.assertFalse(Rfp.objects.filter(workspace=new_workspace).exists())
        self.assertFalse(CapabilityDoc.objects.filter(workspace=new_workspace).exists())
        self.assertFalse(Proposal.objects.filter(workspace=new_workspace).exists())
        self.assertFalse(Notification.objects.filter(user=removed, workspace=self.workspace).exists())
        self.assertNotEqual(self.workspace.invite_code, self.old_invite_code)

        member_client = self.client_for(removed.id)
        profile = member_client.get("/api/auth/me/")
        self.assertEqual(profile.data["workspace"]["name"], new_workspace.name)
        self.assertTrue(profile.data["workspace"]["is_owner"])
        self.assertEqual(profile.data["workspace"]["members"], [{
            "id": removed.id,
            "username": removed.username,
            "full_name": "Member Person",
            "is_owner": True,
        }])
        self.assertEqual(member_client.get("/api/rfps/").data, [])
        self.assertEqual(member_client.get("/api/library/").data, [])

        old_workspace_endpoints = [
            ("get", f"/api/rfps/{self.rfp.id}/"),
            ("get", f"/api/rfps/{self.rfp.id}/file/"),
            ("get", f"/api/library/{self.doc.id}/"),
            ("get", f"/api/library/{self.doc.id}/file/"),
            ("get", f"/api/proposals/{self.proposal.id}/"),
            ("get", f"/api/proposals/{self.proposal.id}/export/"),
            ("patch", f"/api/sections/{self.section.id}/"),
        ]
        for method, endpoint in old_workspace_endpoints:
            with self.subTest(endpoint=endpoint):
                response = getattr(member_client, method)(endpoint, {"content": "not allowed"})
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

        owner_client = self.client_for(self.owner.id)
        rfp = owner_client.get("/api/rfps/").data[0]
        document = owner_client.get("/api/library/").data[0]
        proposal = owner_client.get(f"/api/proposals/{self.proposal.id}/").data
        self.assertEqual(rfp["owner_name"], "Member Person (former member)")
        self.assertEqual(document["uploaded_by_name"], "Member Person (former member)")
        self.assertEqual(proposal["sections"][0]["last_editor_name"], "Member Person (former member)")
        self.assertTrue(Rfp.objects.filter(pk=self.rfp.id, owner=removed, workspace=self.workspace).exists())
        self.assertTrue(CapabilityDoc.objects.filter(pk=self.doc.id, uploaded_by=removed).exists())

        rejected = owner_client.post(
            "/api/auth/register/",
            {"username": "old-code-joiner", "password": "valid-password", "invite_code": self.old_invite_code},
            format="json",
        )
        self.assertEqual(rejected.status_code, status.HTTP_400_BAD_REQUEST)
        accepted = owner_client.post(
            "/api/auth/register/",
            {"username": "new-code-joiner", "password": "valid-password", "invite_code": self.workspace.invite_code},
            format="json",
        )
        self.assertEqual(accepted.status_code, status.HTTP_201_CREATED)
        invited = get_user_model().objects.get(username="new-code-joiner")
        self.assertEqual(workspace_for(invited).id, self.workspace.id)

    def test_non_owner_cannot_remove_and_foreign_member_is_not_found(self):
        member_client = self.client_for(self.member.id)
        forbidden = member_client.delete(f"/api/auth/workspace/members/{self.owner.id}/")
        self.assertEqual(forbidden.status_code, status.HTTP_403_FORBIDDEN)
        foreign = self.client_for(self.owner.id).delete(
            f"/api/auth/workspace/members/{self.foreign_user.id}/"
        )
        self.assertEqual(foreign.status_code, status.HTTP_404_NOT_FOUND)

    def test_owner_cannot_be_removed_or_leave(self):
        owner_client = self.client_for(self.owner.id)
        remove_owner = owner_client.delete(f"/api/auth/workspace/members/{self.owner.id}/")
        leave = owner_client.post("/api/auth/workspace/leave/", {}, format="json")

        self.assertEqual(remove_owner.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(leave.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn("Transfer ownership first", leave.data["detail"])
        self.assertEqual(workspace_for(get_user_model().objects.get(pk=self.owner.id)), self.workspace)

    def test_member_can_leave_and_owner_is_notified(self):
        old_invite_code = self.workspace.invite_code
        response = self.client_for(self.member.id).post("/api/auth/workspace/leave/", {}, format="json")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("invite code was changed", response.data["detail"])
        member = get_user_model().objects.get(pk=self.member.id)
        new_workspace = workspace_for(member)
        self.workspace.refresh_from_db()
        self.assertEqual(new_workspace.name, "Member Person's workspace")
        self.assertEqual(new_workspace.owner_id, member.id)
        self.assertFalse(Rfp.objects.filter(workspace=new_workspace).exists())
        self.assertNotEqual(self.workspace.invite_code, old_invite_code)
        self.assertFalse(Notification.objects.filter(user=member, workspace=self.workspace).exists())
        owner_notification = Notification.objects.get(user=self.owner, workspace=self.workspace)
        self.assertIn("Member Person left", owner_notification.message)

    def test_transfer_changes_owner_and_old_owner_loses_owner_permissions(self):
        owner_client = self.client_for(self.owner.id)
        member_client = self.client_for(self.member.id)
        denied = member_client.post(
            "/api/auth/workspace/transfer/", {"user_id": self.owner.id}, format="json"
        )
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)

        transferred = owner_client.post(
            "/api/auth/workspace/transfer/", {"user_id": self.member.id}, format="json"
        )
        self.assertEqual(transferred.status_code, status.HTTP_200_OK)
        old_owner_profile = self.client_for(self.owner.id).get("/api/auth/me/").data
        new_owner_profile = self.client_for(self.member.id).get("/api/auth/me/").data
        self.assertFalse(old_owner_profile["workspace"]["is_owner"])
        self.assertTrue(new_owner_profile["workspace"]["is_owner"])
        self.assertFalse(next(
            member["is_owner"]
            for member in old_owner_profile["workspace"]["members"]
            if member["id"] == self.owner.id
        ))
        self.assertEqual(
            self.client_for(self.owner.id).delete(f"/api/auth/workspace/members/{self.member.id}/").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client_for(self.member.id).delete(f"/api/auth/workspace/members/{self.owner.id}/").status_code,
            status.HTTP_200_OK,
        )

    def test_removal_closes_live_socket_and_blocks_reconnection(self):
        owner_client = self.client_for(self.owner.id)

        async def exercise_socket():
            try:
                app = URLRouter([path("ws/proposals/<int:proposal_id>/", ProposalConsumer.as_asgi())])
                communicator = WebsocketCommunicator(app, f"/ws/proposals/{self.proposal.id}/")
                member = await sync_to_async(get_user_model().objects.get, thread_sensitive=True)(
                    pk=self.member.id
                )
                communicator.scope["user"] = member
                connected, _ = await communicator.connect()
                self.assertTrue(connected)

                response = await sync_to_async(
                    owner_client.delete, thread_sensitive=True
                )(f"/api/auth/workspace/members/{self.member.id}/")
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                closed = await communicator.receive_output(timeout=2)
                self.assertEqual(closed["type"], "websocket.close")
                self.assertEqual(closed["code"], 4403)

                rejected = WebsocketCommunicator(app, f"/ws/proposals/{self.proposal.id}/")
                member = await sync_to_async(get_user_model().objects.get, thread_sensitive=True)(
                    pk=self.member.id
                )
                rejected.scope["user"] = member
                connected, _ = await rejected.connect()
                self.assertFalse(connected)
            finally:
                await sync_to_async(connections.close_all, thread_sensitive=True)()

        asyncio.run(exercise_socket())


class CleanupTestUsersCommandTests(TestCase):
    def create_user(self, username, is_superuser=False):
        User = get_user_model()
        if is_superuser:
            return User.objects.create_superuser(
                username=username, email=f"{username}@example.com", password="valid-password"
            )
        return User.objects.create_user(username=username, password="valid-password")

    def add_workspace_data(self, user):
        workspace = workspace_for(user)
        rfp = Rfp.objects.create(
            owner=user,
            workspace=workspace,
            title="Cleanup test RFP",
            file="rfps/cleanup.pdf",
            status="ready",
        )
        doc = CapabilityDoc.objects.create(
            uploaded_by=user,
            workspace=workspace,
            title="Cleanup test library document",
            file="library/cleanup.pdf",
            status="ready",
        )
        proposal = Proposal.objects.create(
            rfp=rfp, workspace=workspace, title="Cleanup test proposal", status="ready"
        )
        notification = Notification.objects.create(
            user=user, workspace=workspace, rfp=rfp, message="Cleanup test notification"
        )
        return workspace, rfp, doc, proposal, notification

    def add_uploads_in_another_workspace(self, user):
        owner = self.create_user("cleanup-shared-owner")
        other_member = self.create_user("cleanup-shared-member")
        shared_workspace = workspace_for(owner)
        for member in (other_member, user):
            membership = member.workspace_membership
            former_workspace = membership.workspace
            membership.workspace = shared_workspace
            membership.save(update_fields=["workspace"])
            former_workspace.delete()

        personal_workspace = Workspace.objects.create(
            name=f"{user.username}'s empty workspace", owner=user
        )
        membership = user.workspace_membership
        membership.workspace = personal_workspace
        membership.save(update_fields=["workspace"])

        rfp = Rfp.objects.create(
            owner=user,
            workspace=shared_workspace,
            title="Kept shared RFP",
            file="rfps/kept-shared.pdf",
            status="ready",
        )
        doc = CapabilityDoc.objects.create(
            uploaded_by=user,
            workspace=shared_workspace,
            title="Kept shared library document",
            file="library/kept-shared.pdf",
            status="ready",
        )
        proposal = Proposal.objects.create(
            rfp=rfp, workspace=shared_workspace, title="Kept shared proposal", status="ready"
        )
        section = ProposalSection.objects.create(
            proposal=proposal,
            workspace=shared_workspace,
            order=0,
            title="Summary",
            content="Shared proposal content",
            last_editor=user,
        )
        return owner, shared_workspace, personal_workspace, rfp, doc, proposal, section

    def test_dry_run_reports_records_and_preserves_everything(self):
        user = self.create_user("cleanup-dry-run")
        workspace, rfp, doc, proposal, notification = self.add_workspace_data(user)
        output = io.StringIO()

        call_command(
            "cleanup_test_users",
            usernames=user.username,
            force=True,
            stdout=output,
        )

        report = output.getvalue()
        self.assertIn("DRY RUN", report)
        self.assertIn(f"Workspace: {workspace.name} (ID {workspace.id})", report)
        self.assertIn("Only member: yes", report)
        self.assertIn(
            "Would remove: 1 RFP(s), 1 library document(s), 1 proposal(s), 1 notification(s)",
            report,
        )
        self.assertTrue(get_user_model().objects.filter(pk=user.pk).exists())
        self.assertTrue(Workspace.objects.filter(pk=workspace.pk).exists())
        self.assertTrue(Rfp.objects.filter(pk=rfp.pk).exists())
        self.assertTrue(CapabilityDoc.objects.filter(pk=doc.pk).exists())
        self.assertTrue(Proposal.objects.filter(pk=proposal.pk).exists())
        self.assertTrue(Notification.objects.filter(pk=notification.pk).exists())

    def test_dry_run_reports_uploads_in_other_workspaces_as_kept(self):
        user = self.create_user("cleanup-kept-dry-run")
        _owner, _shared, personal, _rfp, _doc, _proposal, _section = (
            self.add_uploads_in_another_workspace(user)
        )
        output = io.StringIO()

        call_command("cleanup_test_users", usernames=user.username, stdout=output)

        report = output.getvalue()
        self.assertIn(f"Workspace: {personal.name} (ID {personal.id})", report)
        self.assertIn(
            "Would remove: 0 RFP(s), 0 library document(s), 0 proposal(s), 0 notification(s)",
            report,
        )
        self.assertIn(
            "Kept in other workspaces: 1 RFP(s) and 1 library document(s) "
            "uploaded by this user (uploader becomes former member)",
            report,
        )
        self.assertTrue(get_user_model().objects.filter(pk=user.pk).exists())

    def test_cleanup_keeps_other_workspace_uploads_and_apis_handle_missing_user(self):
        user = self.create_user("cleanup-kept-user")
        owner, shared_workspace, personal, rfp, doc, proposal, section = (
            self.add_uploads_in_another_workspace(user)
        )
        output = io.StringIO()

        call_command(
            "cleanup_test_users",
            usernames=user.username,
            confirm=True,
            stdout=output,
        )

        self.assertFalse(get_user_model().objects.filter(pk=user.pk).exists())
        self.assertFalse(Workspace.objects.filter(pk=personal.pk).exists())
        self.assertTrue(Workspace.objects.filter(pk=shared_workspace.pk).exists())
        rfp.refresh_from_db()
        doc.refresh_from_db()
        section.refresh_from_db()
        self.assertIsNone(rfp.owner_id)
        self.assertIsNone(doc.uploaded_by_id)
        self.assertIsNone(section.last_editor_id)
        self.assertIn("Kept in other workspaces: 1 RFP(s) and 1 library document(s)", output.getvalue())

        from rest_framework.test import APIClient

        client = APIClient()
        client.force_authenticate(owner)
        dashboard = client.get("/api/dashboard/")
        rfps = client.get("/api/rfps/")
        rfp_detail = client.get(f"/api/rfps/{rfp.id}/")
        library = client.get("/api/library/")
        proposal_detail = client.get(f"/api/proposals/{proposal.id}/")
        proposal_export = client.get(f"/api/proposals/{proposal.id}/export/")
        profile = client.get("/api/auth/me/")

        self.assertEqual(dashboard.status_code, 200)
        self.assertEqual(rfps.status_code, 200)
        self.assertEqual(rfp_detail.status_code, 200)
        self.assertEqual(rfp_detail.data["owner_name"], "(former member)")
        self.assertEqual(rfps.data[0]["owner_name"], "(former member)")
        self.assertEqual(library.status_code, 200)
        self.assertEqual(library.data[0]["uploaded_by_name"], "(former member)")
        self.assertEqual(proposal_detail.status_code, 200)
        self.assertEqual(proposal_detail.data["sections"][0]["last_editor_name"], "(former member)")
        self.assertEqual(proposal_export.status_code, 200)
        self.assertEqual(profile.status_code, 200)
    def test_confirmed_removal_deletes_empty_user_and_owned_workspace(self):
        user = self.create_user("cleanup-empty")
        workspace = workspace_for(user)
        output = io.StringIO()

        call_command(
            "cleanup_test_users",
            usernames=user.username,
            confirm=True,
            stdout=output,
        )

        self.assertIn(f"Removed {user.username}", output.getvalue())
        self.assertFalse(get_user_model().objects.filter(pk=user.pk).exists())
        self.assertFalse(Workspace.objects.filter(pk=workspace.pk).exists())

    def test_confirmed_force_removal_deletes_workspace_data(self):
        user = self.create_user("cleanup-force")
        workspace, rfp, doc, proposal, notification = self.add_workspace_data(user)
        output = io.StringIO()

        call_command(
            "cleanup_test_users",
            usernames=user.username,
            confirm=True,
            force=True,
            stdout=output,
        )

        self.assertIn(
            "RFPs: 1, library documents: 1, proposals: 1, notifications: 1",
            output.getvalue(),
        )
        self.assertFalse(get_user_model().objects.filter(pk=user.pk).exists())
        self.assertFalse(Workspace.objects.filter(pk=workspace.pk).exists())
        self.assertFalse(Rfp.objects.filter(pk=rfp.pk).exists())
        self.assertFalse(CapabilityDoc.objects.filter(pk=doc.pk).exists())
        self.assertFalse(Proposal.objects.filter(pk=proposal.pk).exists())
        self.assertFalse(Notification.objects.filter(pk=notification.pk).exists())

    def test_confirm_refuses_populated_workspace_without_force(self):
        user = self.create_user("cleanup-populated")
        workspace, rfp, _doc, _proposal, _notification = self.add_workspace_data(user)
        output = io.StringIO()

        with self.assertRaisesMessage(CommandError, "failed the safety checks"):
            call_command(
                "cleanup_test_users",
                usernames=user.username,
                confirm=True,
                stdout=output,
            )

        self.assertIn("--force", output.getvalue())
        self.assertTrue(get_user_model().objects.filter(pk=user.pk).exists())
        self.assertTrue(Workspace.objects.filter(pk=workspace.pk).exists())
        self.assertTrue(Rfp.objects.filter(pk=rfp.pk).exists())

    def test_confirm_refuses_superuser(self):
        user = self.create_user("cleanup-admin", is_superuser=True)

        with self.assertRaisesMessage(CommandError, "failed the safety checks"):
            call_command("cleanup_test_users", usernames=user.username, confirm=True)

        self.assertTrue(get_user_model().objects.filter(pk=user.pk).exists())

    def test_confirm_refuses_workspace_with_other_members_and_keeps_batch_intact(self):
        eligible = self.create_user("cleanup-eligible")
        shared_owner = self.create_user("cleanup-shared-owner")
        other_member = self.create_user("cleanup-other-member")
        shared_workspace = workspace_for(shared_owner)
        other_membership = other_member.workspace_membership
        former_workspace = other_membership.workspace
        other_membership.workspace = shared_workspace
        other_membership.save(update_fields=["workspace"])
        former_workspace.delete()
        output = io.StringIO()

        with self.assertRaisesMessage(CommandError, "failed the safety checks"):
            call_command(
                "cleanup_test_users",
                usernames=f"{eligible.username},{shared_owner.username}",
                confirm=True,
                stdout=output,
            )

        self.assertIn("other member(s)", output.getvalue())
        self.assertTrue(get_user_model().objects.filter(pk=eligible.pk).exists())
        self.assertTrue(get_user_model().objects.filter(pk=shared_owner.pk).exists())

    def test_confirm_refuses_owner_of_another_workspace_with_members(self):
        owner = self.create_user("cleanup-multi-owner")
        member = self.create_user("cleanup-owned-workspace-member")
        owned_workspace = Workspace.objects.create(name="Populated owned workspace", owner=owner)
        member_membership = member.workspace_membership
        former_workspace = member_membership.workspace
        member_membership.workspace = owned_workspace
        member_membership.save(update_fields=["workspace"])
        former_workspace.delete()

        with self.assertRaisesMessage(CommandError, "failed the safety checks"):
            call_command("cleanup_test_users", usernames=owner.username, confirm=True)

        self.assertTrue(get_user_model().objects.filter(pk=owner.pk).exists())
        self.assertTrue(Workspace.objects.filter(pk=owned_workspace.pk).exists())
