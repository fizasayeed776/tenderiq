import os
import re
import tempfile
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import path
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from asgiref.sync import async_to_sync
from rest_framework.test import APIRequestFactory
from rest_framework import status
from django.core.files.uploadedfile import SimpleUploadedFile

from .services.analysis import SYSTEM_META, SYSTEM_REQ, _clean_llm, _heuristic
from .services.documents import looks_like_rfp_text
from .services.drafting import remove_citation_markers
from .services.rag import SCORE_SYSTEM, index_document, score_requirements
from .consumers import ProposalConsumer
from .models import CapabilityDoc, Notification, Proposal, ProposalSection, Requirement, Rfp, Workspace, workspace_for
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
