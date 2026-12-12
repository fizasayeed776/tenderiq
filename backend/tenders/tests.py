import asyncio
import importlib
import io
import math
import os
import re
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connections
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import clear_url_caches, path
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from asgiref.sync import async_to_sync, sync_to_async
from rest_framework.test import APIClient, APIRequestFactory
from rest_framework import status
from django.core.files.uploadedfile import SimpleUploadedFile

from .services.analysis import SYSTEM_META, SYSTEM_REQ, _clean_llm, _heuristic
from .services.documents import looks_like_rfp_text
from .services.drafting import remove_citation_markers, verify_claims, write_section
from .services.rag import (
    SCORE_SYSTEM,
    _verified_evidence_quote,
    embed,
    index_document,
    retrieve,
    score_requirements,
)
from .consumers import ProposalConsumer
from .models import (
    CapabilityDoc, Chunk, Notification, Proposal, ProposalSection, Requirement, Rfp,
    Workspace, WorkspaceMembership, workspace_for,
)
from .serializers import RfpSerializer
from .tasks import draft_proposal, process_rfp, rescore_rfp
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

    def test_submission_constraints_are_categorized_by_fallback_and_ai_cleaner(self):
        examples = (
            "Responses must not exceed 20 pages.",
            "Pricing must be in AUD excluding GST.",
        )

        fallback_items = [_heuristic(example)[0] for example in examples]
        ai_items = _clean_llm(
            [{"text": example, "category": "Commercial", "mandatory": True} for example in examples]
        )

        self.assertEqual([item["category"] for item in fallback_items], ["Submission rules"] * 2)
        self.assertEqual([item["category"] for item in ai_items], ["Submission rules"] * 2)

    @patch("tenders.services.drafting.llm.enabled", return_value=False)
    def test_unverified_named_account_manager_promise_is_replaced(self, _enabled):
        generated = "Clients will be supported by a dedicated, named account manager based in Australia."
        evidence = [{"content": "Our company provides 24/7 monitoring of AWS workloads using CloudWatch."}]

        verified, replaced = verify_claims(generated, evidence)

        self.assertEqual(replaced, 1)
        self.assertIn("[To be confirmed:", verified)
        self.assertTrue(
            verified.startswith("[To be confirmed: dedicated named account manager based in Australia]")
        )

    @patch("tenders.services.drafting.llm.enabled", return_value=False)
    def test_courtesy_sentence_is_not_replaced_by_a_marker(self, _enabled):
        generated = (
            "MediTech Solutions welcomes the opportunity to submit our proposal to supply install "
            "a modern system."
        )

        verified, replaced = verify_claims(generated, [])

        self.assertEqual(replaced, 0)
        self.assertNotIn("[To be confirmed:", verified)
        self.assertNotIn("supply", verified)

    @patch("tenders.services.drafting.retrieve")
    @patch("tenders.services.drafting.llm.enabled", return_value=False)
    def test_project_manager_claim_is_checked_against_whole_library(self, _enabled, retrieve):
        claim = (
            "Every project has a dedicated project manager and a named technical lead "
            "for the full contract period."
        )
        retrieve.return_value = [{"content": claim}]

        verified, replaced = verify_claims(
            "Our company provides a dedicated project manager.",
            [{"content": "The company provides cloud monitoring."}],
            workspace_id=1,
        )

        self.assertEqual(replaced, 0)
        self.assertNotIn("[To be confirmed:", verified)
        retrieve.assert_called_once()

    @patch("tenders.services.drafting.retrieve")
    @patch("tenders.services.drafting.llm.enabled", return_value=False)
    def test_draft_searches_for_staffing_claim_and_preserves_layout(self, _enabled, retrieve):
        claim = "We will provide a dedicated project manager."
        retrieve.return_value = [{
            "content": "Every project has a dedicated project\nmanager and a named technical lead."
        }]
        draft = f"Introduction.\n\n- {claim}\n- Closing statement."
        verified, replaced = verify_claims(draft, [], workspace_id=1)
        retrieve.assert_called_once_with(f"- {claim}", k=4, workspace_id=1)
        self.assertEqual((verified, replaced), (draft, 0))

    @patch("tenders.services.drafting.llm.enabled", return_value=False)
    def test_marketing_filler_is_removed_without_changing_marker_format(self, _enabled):
        verified, replaced = verify_claims(
            "The robust platform is fully prepared for delivery.",
            [{"content": "The platform is available for delivery."}],
        )

        self.assertIn("platform", verified)
        self.assertNotIn("robust", verified.lower())
        self.assertNotIn("fully prepared", verified.lower())
        for marker in re.findall(r"\[To be confirmed:[^\]]*\]", verified):
            self.assertLessEqual(len(marker), 120)
            self.assertLessEqual(len(marker[len("[To be confirmed: "):-1].split()), 12)
            self.assertNotRegex(marker, r"\b(?:to|and|or|with|of|the|a|supply)\]$")

    @patch("tenders.services.drafting.llm.enabled", return_value=False)
    def test_rfp_needs_are_not_mistaken_for_company_commitments(self, _enabled):
        requirement = "The vendor shall provide an offline mode for nursing stations."
        text = "The tender requires an offline mode for nursing stations. The system shall provide an offline mode for nursing stations."

        verified, replaced = verify_claims(text, [], [requirement])

        self.assertEqual(replaced, 0)
        self.assertEqual(" ".join(verified.split()), text)

    @patch("tenders.services.drafting.llm.enabled", return_value=False)
    def test_company_commitment_is_still_checked_when_requirement_is_similar(self, _enabled):
        requirement = "The vendor shall provide an offline mode for nursing stations."

        verified, replaced = verify_claims("Our company will provide an offline mode.", [], [requirement])

        self.assertEqual(replaced, 1)
        self.assertTrue(verified.startswith("[To be confirmed: offline mode]"))

    @patch("tenders.services.drafting.llm.enabled", return_value=False)
    def test_legacy_long_markers_become_attributed_text_or_remove_marketing(self, _enabled):
        client_need = (
            "City General Hospital requires a comprehensive, secure, and modern Hospital Information "
            "Management System to replace fragmented and paper-based processes across core hospital opera"
        )
        marketing_claim = (
            "MediTech Solutions is exceptionally well-positioned to serve as your trusted partner "
            "for this 36-month initiative"
        )
        generated = (
            f"[To be confirmed: verify {client_need}] "
            f"[To be confirmed: verify {marketing_claim}]"
        )

        verified, replaced = verify_claims(generated, [])
        markers = re.findall(r"\[To be confirmed:[^\]]*\]", verified)

        self.assertEqual(replaced, 1)
        self.assertIn(client_need, verified)
        self.assertNotRegex(verified, r"\[To be confirmed:[^\]]*City General Hospital")
        self.assertNotIn("verify", verified.lower())
        self.assertNotIn("exceptionally well-positioned", verified)
        self.assertTrue(all(len(marker) <= 120 for marker in markers))
        self.assertTrue(all(re.search(r"\w\]$", marker) for marker in markers))

    def test_confirmation_notes_are_normalized_without_nested_brackets_or_trailing_colon(self):
        text = "[To be confirmed: verify [the named manager] in the tender:]"

        normalized = remove_citation_markers(text)

        self.assertEqual(normalized, "[To be confirmed: the named manager in the tender]")
        self.assertNotIn("]]", normalized)
        self.assertNotIn(":]", normalized)

    def test_confirmation_note_limits_use_complete_words(self):
        text = "[To be confirmed: " + " ".join(["supporting-fact"] * 20) + "]"

        normalized = remove_citation_markers(text)
        marker = re.search(r"\[To be confirmed:[^\]]*\]", normalized).group(0)

        self.assertLessEqual(len(marker), 120)
        self.assertLessEqual(len(marker[len("[To be confirmed: "):-1].split()), 12)
        self.assertTrue(re.search(r"\w\]$", marker))

    @patch("tenders.services.drafting.retrieve", return_value=[])
    def test_draft_section_without_evidence_has_notice_and_supply_list(self, _retrieve):
        rfp = SimpleNamespace(workspace_id=1, summary="", title="Hospital RFP", issuer="")

        content, replaced = write_section("Technical Approach", "Describe the approach.", rfp, [])

        self.assertEqual(replaced, 0)
        self.assertTrue(content.startswith("No company evidence found for this section."))
        self.assertEqual(content.count("No company evidence found for this section."), 1)
        self.assertIn("Items to supply:", content)
        self.assertNotIn("[To be confirmed:", content)

    @patch(
        "tenders.services.drafting.retrieve",
        return_value=[{
            "doc_title": "MediTech profile",
            "content": "Our company provides 24/7 support with a 30 minute response time.",
        }],
    )
    @patch("tenders.services.drafting.llm.enabled", return_value=False)
    def test_draft_with_evidence_keeps_real_company_facts(self, _enabled, _retrieve):
        rfp = SimpleNamespace(workspace_id=1, summary="", title="Hospital RFP", issuer="")

        content, replaced = write_section("Executive Summary", "Summarize.", rfp, [])

        self.assertEqual(replaced, 0)
        self.assertIn("24/7 support", content)
        self.assertIn("30 minute response time", content)

    @patch("tenders.services.drafting.llm.enabled", return_value=False)
    def test_rule_verifier_keeps_claims_supported_by_evidence(self, _enabled):
        claim = "Our company runs 24/7 monitoring of AWS workloads using CloudWatch and PagerDuty."

        verified, replaced = verify_claims(claim, [{"content": claim}])

        self.assertEqual(verified, claim)
        self.assertEqual(replaced, 0)

    @patch("tenders.services.drafting.llm.ask_json", return_value=[{"id": 0, "supported": False}])
    @patch("tenders.services.drafting.llm.enabled", return_value=True)
    def test_ai_verifier_replaces_a_claim_it_cannot_ground(self, _enabled, ask_json):
        verified, replaced = verify_claims(
            "The company guarantees support within 2 hours.",
            [{"content": "The company provides support during business hours."}],
        )

        self.assertEqual(replaced, 1)
        self.assertIn("[To be confirmed:", verified)
        self.assertIn("within 2 hours", ask_json.call_args.args[1])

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

    @patch("tenders.services.rag.llm.enabled", return_value=True)
    @patch("tenders.services.rag.llm.ask_json", return_value=[])
    @patch("tenders.services.rag.retrieve")
    @patch("tenders.services.rag.Chunk.objects.filter")
    @patch("tenders.services.rag.Requirement.objects.bulk_update")
    def test_incomplete_ai_scoring_preserves_existing_scores(
        self, bulk_update, chunk_filter, retrieve, _ask_json, _llm_enabled
    ):
        chunk_filter.return_value.exists.return_value = True
        retrieve.return_value = [
            {"doc_id": 1, "doc_title": "Company profile", "similarity": 0.9, "content": "Evidence"}
        ]
        requirement = SimpleNamespace(
            id=1,
            category="Technical",
            text="The supplier must provide support.",
            fit_score=82,
            fit_is_basic=False,
            fit_reason="Previous AI score",
            matched_sources=[{"doc": "Previous evidence"}],
        )
        rfp = SimpleNamespace(workspace_id=1, requirements=SimpleNamespace(all=lambda: [requirement]))

        with self.assertRaises(ValueError):
            score_requirements(rfp)

        self.assertEqual(requirement.fit_score, 82)
        self.assertEqual(requirement.fit_reason, "Previous AI score")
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

    @patch("tenders.services.rag.llm.ask_json")
    @patch("tenders.services.rag.Requirement.objects.bulk_update")
    def test_submission_rules_are_not_scored_or_sent_to_ai(self, bulk_update, ask_json):
        requirement = SimpleNamespace(
            id=1,
            category="Submission rules",
            fit_score=0,
            fit_is_basic=True,
            fit_reason="Old fit",
            matched_sources=[{"doc": "Old evidence"}],
        )
        rfp = SimpleNamespace(workspace_id=1, requirements=SimpleNamespace(all=lambda: [requirement]))

        score_requirements(rfp)

        self.assertIsNone(requirement.fit_score)
        self.assertFalse(requirement.fit_is_basic)
        self.assertEqual(requirement.matched_sources, [])
        self.assertEqual(requirement.fit_reason, "Submission rules are response constraints, not company capabilities.")
        ask_json.assert_not_called()
        bulk_update.assert_called_once()

    @patch("tenders.services.rag.llm.enabled", return_value=False)
    @patch("tenders.services.rag.retrieve", return_value=[])
    @patch("tenders.services.rag.Chunk.objects.filter")
    @patch("tenders.services.rag.Requirement.objects.bulk_update")
    def test_no_passage_above_cutoff_gets_zero_and_no_evidence_reason(
        self, bulk_update, chunk_filter, _retrieve, _llm_enabled
    ):
        chunk_filter.return_value.exists.return_value = True
        requirement = SimpleNamespace(
            id=1,
            category="Technical",
            text="The supplier must provide support.",
        )
        rfp = SimpleNamespace(workspace_id=1, requirements=SimpleNamespace(all=lambda: [requirement]))

        score_requirements(rfp)

        self.assertEqual(requirement.fit_score, 0)
        self.assertEqual(requirement.fit_reason, "No relevant evidence in the capability library")
        self.assertEqual(requirement.matched_sources, [])
        bulk_update.assert_called_once()


class RuntimeSettingsTests(SimpleTestCase):
    def test_admin_route_is_absent_when_disabled(self):
        import config.urls

        previous = settings.ENABLE_ADMIN
        try:
            with override_settings(ENABLE_ADMIN=False):
                importlib.reload(config.urls)
                clear_url_caches()
                response = APIClient().get("/admin/")
                self.assertEqual(response.status_code, 404)
        finally:
            with override_settings(ENABLE_ADMIN=previous):
                importlib.reload(config.urls)
            clear_url_caches()

    def test_debug_off_api_request_is_json_only(self):
        environment = os.environ.copy()
        environment.update({
            "DJANGO_DEBUG": "0",
            "DJANGO_SECRET_KEY": "test-only-random-secret-for-runtime-settings",
        })
        backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "import config.settings as s; print(','.join(s.REST_FRAMEWORK['DEFAULT_RENDERER_CLASSES']))",
            ],
            cwd=backend_dir,
            env=environment,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("BrowsableAPIRenderer", result.stdout)

        response = APIClient().get("/api/auth/config/", HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("application/json"))

    def test_debug_off_rejects_the_development_secret(self):
        environment = os.environ.copy()
        environment.update({"DJANGO_DEBUG": "0", "DJANGO_SECRET_KEY": "dev-only-secret-key"})
        backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        result = subprocess.run(
            [sys.executable, "-c", "import config.settings"],
            cwd=backend_dir,
            env=environment,
            capture_output=True,
            text=True,
            timeout=20,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DJANGO_SECRET_KEY must be replaced", result.stderr)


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


class EvidenceQuoteGroundingTests(TestCase):
    support_passage = (
        "Our company provides 24/7 technical support for critical issues with a response time of 30 minutes."
    )

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="quote-grounding-user", password="valid-password"
        )
        self.workspace = workspace_for(self.user)
        self.doc = CapabilityDoc.objects.create(
            uploaded_by=self.user,
            workspace=self.workspace,
            title="Support capabilities",
            file="library/support.txt",
            status="ready",
        )
        Chunk.objects.create(
            doc=self.doc,
            workspace=self.workspace,
            position=0,
            content=self.support_passage,
            embedding=[0.0] * 383 + [1.0],
        )
        self.rfp = Rfp.objects.create(
            owner=self.user,
            workspace=self.workspace,
            title="Hospital RFP",
            file="rfps/hospital.txt",
            status="ready",
        )
        self.requirements = [
            Requirement.objects.create(
                rfp=self.rfp,
                workspace=self.workspace,
                order=order,
                text=text,
                category="Technical",
            )
            for order, text in enumerate(
                (
                    "The vendor should offer a mobile application for doctors.",
                    "The system should include AI-assisted clinical alerts.",
                    "The vendor shall provide 24/7 technical support with a 30-minute response time.",
                )
            )
        ]
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_ai_scores_need_a_quote_that_occurs_in_the_supplied_passage(self):
        hit = {
            "doc_id": self.doc.id,
            "doc_title": self.doc.title,
            "similarity": 0.9,
            "content": self.support_passage,
        }

        def mocked_score(_system, prompt):
            ids = [int(value) for value in re.findall(r"### id=(\d+)", prompt)]
            quotes = {
                self.requirements[0].id: "Mobile application for doctors",
                self.requirements[1].id: "AI-assisted clinical alerts",
                self.requirements[2].id: (
                    "24/7 technical support for critical issues with a response time of 30 minutes"
                ),
            }
            return [
                {
                    "id": requirement_id,
                    "score": 100,
                    "reason": "The company can meet this requirement.",
                    "evidence_quote": quotes[requirement_id],
                }
                for requirement_id in ids
            ]

        with patch("tenders.services.rag.retrieve", return_value=[hit]), \
                patch("tenders.services.rag.llm.enabled", return_value=True), \
                patch("tenders.services.rag.llm.ask_json", side_effect=mocked_score):
            score_requirements(self.rfp)

        mobile, alerts, support = [
            Requirement.objects.get(pk=requirement.pk) for requirement in self.requirements
        ]
        for requirement in (mobile, alerts):
            with self.subTest(requirement=requirement.text):
                self.assertLessEqual(requirement.fit_score, 40)
                self.assertEqual(
                    requirement.fit_reason,
                    "No supporting statement found in the capability library",
                )
                self.assertTrue(requirement.fit_is_unverified)
                self.assertEqual(requirement.fit_evidence_quote, "")
        self.assertGreaterEqual(support.fit_score, 70)
        self.assertEqual(
            support.fit_evidence_quote,
            "24/7 technical support for critical issues with a response time of 30 minutes",
        )
        self.assertFalse(support.fit_is_unverified)
        response = self.client.get(f"/api/rfps/{self.rfp.id}/requirements/")
        support_detail = next(item for item in response.data if item["id"] == support.id)
        self.assertEqual(support_detail["fit_evidence_quote"], support.fit_evidence_quote)
        self.assertIn(self.support_passage, support_detail["matched_sources"][0]["content"])
        self.assertTrue(response.data[0]["fit_is_unverified"])

    def test_quote_not_present_in_any_passage_is_rejected(self):
        self.assertEqual(
            _verified_evidence_quote(
                "Mobile application for doctors",
                [{"content": self.support_passage}],
            ),
            "",
        )

    def test_quote_validation_ignores_formatting_but_rejects_partial_words(self):
        passage = "AI-assisted clinical alerts for dangerous drug interactions."
        self.assertEqual(
            _verified_evidence_quote(
                "ai assisted clinical alerts for dangerous drug interactions",
                [{"content": passage}],
            ),
            passage.rstrip("."),
        )
        self.assertEqual(
            _verified_evidence_quote(
                "AI-assisted clinical alerts f",
                [{"content": passage}],
            ),
            "",
        )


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
            return [{
                "id": int(match.group(1)),
                "score": 86,
                "reason": "Company evidence confirms support.",
                "evidence_quote": "technical support for enterprise platforms",
            }]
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
            query = "The supplier must provide technical support for the proposed platform."
            self.assertTrue(retrieve(query, workspace_id=self.workspace.id))
            rfp = self.create_rfp()
            process_rfp(rfp.id)

        rfp.refresh_from_db()
        requirement = rfp.requirements.get()
        passage = rfp.workspace.chunks.get()
        self.assertEqual(rfp.status, "ready")
        self.assertEqual(requirement.workspace_id, self.workspace.id)
        self.assertEqual(passage.workspace_id, self.workspace.id)
        self.assertEqual(requirement.fit_score, 86, requirement.fit_reason)

    def test_reanalysis_reclassifies_existing_submission_rules(self):
        source_text = (
            "Responses must not exceed 20 pages. Pricing must be in AUD excluding GST. "
            "The supplier must provide technical support."
        )
        with self.processing_environment(), \
                patch("tenders.services.analysis.llm.enabled", return_value=False), \
                patch("tenders.services.rag.llm.enabled", return_value=False), \
                patch("tenders.tasks.check_deadlines.delay"):
            rfp = Rfp.objects.create(
                owner=self.user,
                workspace=self.workspace,
                title="Existing RFP",
                file=SimpleUploadedFile("existing-rfp.txt", source_text.encode()),
                status="ready",
            )
            Requirement.objects.create(
                rfp=rfp,
                workspace=self.workspace,
                order=0,
                text="Responses must not exceed 20 pages.",
                category="Commercial",
            )

            process_rfp(rfp.id)

        self.assertEqual(
            list(rfp.requirements.order_by("order").values_list("category", flat=True)),
            ["Submission rules", "Submission rules", "Technical"],
        )

    def test_drafting_task_persists_number_of_replaced_claims(self):
        rfp = self.create_rfp()
        proposal = Proposal.objects.create(rfp=rfp, workspace=self.workspace, title="Test proposal")
        generated_sections = [("Evidence-backed content.", 1)] + [("No unsupported claims.", 0)] * 5

        with patch("tenders.tasks.drafting.write_section", side_effect=generated_sections):
            draft_proposal(rfp.id)

        proposal.refresh_from_db()
        self.assertEqual(proposal.claims_replaced, 1)
        self.assertEqual(proposal.sections.count(), len(generated_sections))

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


class LibraryRelevanceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="relevance-user", password="valid-password")
        self.workspace = workspace_for(self.user)
        content = (
            "Our company provides 24/7 support to managed-service clients and is certified to ISO 27001."
        )
        doc = CapabilityDoc.objects.create(
            uploaded_by=self.user,
            workspace=self.workspace,
            title="Support and certification evidence",
            file="library/support-evidence.txt",
            status="ready",
        )
        Chunk.objects.create(
            doc=doc,
            workspace=self.workspace,
            position=0,
            content=content,
            embedding=embed(content),
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_unrelated_recipe_query_returns_no_passages(self):
        response = self.client.get("/api/library/search/?q=chocolate%20cake%20recipe")
        self.assertEqual(response.data, [])

    def test_relevant_short_support_and_certification_queries_find_evidence(self):
        for query in ("24/7 support", "ISO 27001"):
            with self.subTest(query=query):
                response = self.client.get(f"/api/library/search/?q={query.replace(' ', '%20')}")
                self.assertTrue(response.data)
                self.assertEqual(response.data[0]["doc_title"], "Support and certification evidence")

    @override_settings(LIBRARY_MIN_SIMILARITY=0.95)
    def test_configured_minimum_similarity_can_suppress_a_weak_match(self):
        response = self.client.get("/api/library/search/?q=24%2F7%20support")
        self.assertEqual(response.data, [])

    @patch("tenders.services.rag.embed", return_value=[0.0] * 384)
    def test_relative_cutoff_removes_matches_far_below_the_best(self, _embed):
        queryset = MagicMock()
        queryset.select_related.return_value = queryset
        queryset.annotate.return_value = queryset
        queryset.order_by.return_value = [
            SimpleNamespace(
                distance=0.2,
                doc_id=1,
                doc=SimpleNamespace(title="Best match", doc_type="capability"),
                content="alpha beta",
            ),
            SimpleNamespace(
                distance=0.2,
                doc_id=2,
                doc=SimpleNamespace(title="Weaker match", doc_type="capability"),
                content="alpha gamma",
            ),
        ]
        with patch("tenders.services.rag.Chunk.objects.filter", return_value=queryset):
            hits = retrieve(
                "alpha beta",
                workspace_id=self.workspace.id,
            )

        self.assertEqual([hit["doc_title"] for hit in hits], ["Best match"])


@override_settings(LIBRARY_MIN_SIMILARITY=0.60, LIBRARY_RELATIVE_SIMILARITY=0.9)
class MediTechCalibrationTests(TestCase):
    PASSAGES = [
        "Our company provides 24/7 technical support for critical incidents with a 30 minute response time.",
        "The company is ISO 27001 certified, with a valid information security management system.",
        "All patient data is encrypted in transit with TLS 1.2 and at rest using AES-256.",
        "The platform provides role-based access control for doctors, nurses, pharmacists, and administrators.",
        "Full audit logging records every access to and change of patient records.",
        "An offline mode for nursing stations synchronises automatically when network connectivity returns.",
        "The platform supports English and Urdu languages.",
        "Daily automated backups and a documented disaster recovery plan are maintained.",
        "The company has trained more than 180 hospital staff through on-site and online sessions.",
        "A mobile application lets doctors view patient charts and approve prescriptions.",
        "AI-assisted clinical alerts identify dangerous drug interactions.",
        "A patient portal supports appointment booking and report downloads.",
        "The system guarantees 99.7 percent uptime, measured monthly.",
    ]
    QUERIES = [
        ("The vendor shall provide 24/7 technical support for critical issues with a response time of 30 minutes.", "24/7 support", "24/7 technical support"),
        ("The vendor shall hold a valid ISO 27001 certificate or equivalent information security certification.", "ISO 27001 certification", "ISO 27001 certified"),
        ("All patient data shall be encrypted in transit using TLS 1.2 or higher and at rest using AES-256.", "TLS and AES-256 encryption", "TLS 1.2 and at rest"),
        ("The system shall support role-based access control with separate permissions for doctors, nurses, pharmacists and administrators.", "role-based access", "role-based access control"),
        ("The system must maintain an audit log of every access to and change of patient records.", "audit log", "audit logging"),
        ("The vendor shall provide an offline mode for nursing stations that synchronises when the network returns.", "offline mode", "offline mode for nursing stations"),
        ("The vendor shall provide daily automated backups and a documented disaster recovery plan.", "backup and disaster recovery", "Daily automated backups"),
        ("The vendor shall deliver training for at least 150 hospital staff before go-live.", "training of 150 staff", "trained more than 180 hospital staff"),
        ("The vendor should offer a mobile application for doctors to view patient charts and approve prescriptions.", "mobile application", "mobile application"),
        ("The system should include AI-assisted clinical alerts for dangerous drug interactions.", "AI clinical alerts", "AI-assisted clinical alerts"),
        ("The vendor should provide a patient portal for booking appointments and downloading reports.", "patient portal", "patient portal"),
        ("The vendor shall guarantee system uptime of at least 99.5 percent, measured monthly.", "99.5 percent uptime", "99.7 percent uptime"),
        ("The vendor shall support English and Urdu languages.", "English and Urdu", "English and Urdu languages"),
    ]

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="meditech-fixture", password="valid-password")
        self.workspace = workspace_for(self.user)
        self.docs = {
            "support": CapabilityDoc.objects.create(
                uploaded_by=self.user,
                workspace=self.workspace,
                title="6. Support, Training and Delivery",
                file="library/meditech-support.txt",
                status="ready",
            ),
            "certifications": CapabilityDoc.objects.create(
                uploaded_by=self.user,
                workspace=self.workspace,
                title="4. Certifications and Compliance",
                file="library/meditech-certifications.txt",
                status="ready",
            ),
            "technical": CapabilityDoc.objects.create(
                uploaded_by=self.user,
                workspace=self.workspace,
                title="3. Technical Capabilities",
                file="library/meditech-technical.txt",
                status="ready",
            ),
        }
        chunks = []
        for index, content in enumerate(self.PASSAGES):
            doc_key = "support" if index in (0, 8) else "certifications" if index == 1 else "technical"
            vector = [0.0] * 384
            vector[index] = 1.0
            chunks.append(
                Chunk(
                    doc=self.docs[doc_key],
                    workspace=self.workspace,
                    position=index,
                    content=content,
                    embedding=vector,
                )
            )
        Chunk.objects.bulk_create(chunks)
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _query_vector(self, query):
        query = query.lower()
        if "chocolate" in query or "football" in query:
            similarity = 0.49
            return [similarity] + [0.0] * 12 + [math.sqrt(1 - similarity ** 2)] + [0.0] * 370
        query_terms = (
            ("24/7", "30 minutes"),
            ("iso", "certif"),
            ("tls", "aes-256", "encrypt"),
            ("role-based", "permissions"),
            ("audit log", "audit logging"),
            ("offline", "network connectivity"),
            ("backup", "disaster recovery"),
            ("training", "staff"),
            ("mobile application", "mobile"),
            ("clinical alert", "drug interaction"),
            ("patient portal", "appointment"),
            ("uptime", "99.5"),
            ("english", "urdu"),
        )
        target = next(
            index
            for index, terms in enumerate(query_terms)
            if any(term in query for term in terms)
        )
        target = (0, 1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 6)[target]
        vector = [0.0] * 384
        vector[target] = 0.70
        vector[13] = math.sqrt(1 - 0.70 ** 2)
        return vector

    def test_full_and_short_hospital_queries_find_the_matching_company_evidence(self):
        for full_query, short_query, expected in self.QUERIES:
            for query in (full_query, short_query):
                with self.subTest(query=query), patch(
                    "tenders.services.rag.embed", side_effect=self._query_vector
                ):
                    hits = retrieve(query, k=6, workspace_id=self.workspace.id)
                    self.assertTrue(hits)
                    self.assertIn(expected.lower(), hits[0]["content"].lower())
                    self.assertGreaterEqual(hits[0]["similarity"], 0.60)

    def test_ui_regression_queries_keep_their_passages_and_document_titles(self):
        cases = [
            ("24/7 support", "6. Support, Training and Delivery"),
            ("ISO 27001 certified", "4. Certifications and Compliance"),
            (
                "The vendor shall provide 24/7 technical support for critical issues with a response time of 30 minutes",
                "6. Support, Training and Delivery",
            ),
            (
                "encryption in transit TLS 1.2 and at rest AES-256",
                "3. Technical Capabilities",
            ),
        ]
        for query, expected_title in cases:
            with self.subTest(query=query), patch("tenders.services.rag.embed", side_effect=self._query_vector):
                response = self.client.get(f"/api/library/search/?q={query.replace(' ', '%20')}")
                self.assertTrue(response.data)
                self.assertEqual(response.data[0]["doc_title"], expected_title)

    def test_unrelated_queries_are_rejected_even_with_a_moderate_vector_match(self):
        for query in ("chocolate cake recipe", "football world cup results"):
            with self.subTest(query=query), patch(
                "tenders.services.rag.embed", side_effect=self._query_vector
            ):
                self.assertEqual(retrieve(query, workspace_id=self.workspace.id), [])

    @patch("tenders.services.rag.llm.ask_json")
    @patch("tenders.services.rag.llm.enabled", return_value=True)
    def test_realistic_supported_requirements_all_score_high_with_sources(self, _enabled, ask_json):
        rfp = Rfp.objects.create(
            owner=self.user,
            workspace=self.workspace,
            title="Hospital RFP",
            file="rfps/hospital.txt",
            status="ready",
        )
        requirements = [
            Requirement.objects.create(
                rfp=rfp,
                workspace=self.workspace,
                order=index,
                text=full_query,
                category="Technical",
            )
            for index, (full_query, _short_query, _expected) in enumerate(self.QUERIES)
        ]

        def score_batch(_system, prompt):
            ids = [int(value) for value in re.findall(r"### id=(\d+)", prompt)]
            quotes = {
                requirement.id: next(
                    expected
                    for full_query, _short_query, expected in self.QUERIES
                    if full_query == requirement.text
                )
                for requirement in requirements
            }
            return [
                {
                    "id": requirement_id,
                    "score": 92,
                    "reason": "The capability is documented in company evidence.",
                    "evidence_quote": quotes[requirement_id],
                }
                for requirement_id in ids
            ]

        ask_json.side_effect = score_batch

        with patch("tenders.services.rag.embed", side_effect=self._query_vector):
            score_requirements(rfp)

        for requirement in requirements:
            with self.subTest(requirement=requirement.text):
                requirement.refresh_from_db()
                self.assertEqual(requirement.fit_score, 92)
                self.assertTrue(requirement.matched_sources)
                self.assertTrue(requirement.fit_evidence_quote)

    @patch("tenders.services.rag.llm.enabled", return_value=False)
    def test_unrelated_query_is_a_zero_score_with_a_no_evidence_reason(self, _enabled):
        rfp = Rfp.objects.create(
            owner=self.user,
            workspace=self.workspace,
            title="Unrelated RFP",
            file="rfps/unrelated.txt",
            status="ready",
        )
        requirement = Requirement.objects.create(
            rfp=rfp,
            workspace=self.workspace,
            order=0,
            text="The supplier should provide chocolate cake recipes.",
            category="Technical",
        )

        with patch("tenders.services.rag.embed", side_effect=self._query_vector):
            score_requirements(rfp)

        requirement.refresh_from_db()
        self.assertEqual(requirement.fit_score, 0)
        self.assertEqual(requirement.fit_reason, "No relevant evidence in the capability library")
        self.assertEqual(requirement.matched_sources, [])
        response = self.client.get(f"/api/rfps/{rfp.id}/requirements/")
        self.assertEqual(response.data[0]["fit_state"], "no_evidence")

    @patch("tenders.services.rag.llm.enabled", return_value=False)
    def test_empty_library_is_not_scored_and_has_an_upload_state(self, _enabled):
        empty_user = get_user_model().objects.create_user(username="empty-library", password="valid-password")
        empty_workspace = workspace_for(empty_user)
        rfp = Rfp.objects.create(
            owner=empty_user,
            workspace=empty_workspace,
            title="Empty library RFP",
            file="rfps/empty.txt",
            status="ready",
        )
        requirement = Requirement.objects.create(
            rfp=rfp,
            workspace=empty_workspace,
            order=0,
            text="The company must provide support.",
            category="Technical",
        )

        score_requirements(rfp)

        requirement.refresh_from_db()
        self.assertIsNone(requirement.fit_score)
        self.assertTrue(requirement.fit_reason.startswith("Capability library is empty"))
        self.client.force_authenticate(empty_user)
        response = self.client.get(f"/api/rfps/{rfp.id}/requirements/")
        self.assertEqual(response.data[0]["fit_state"], "library_empty")
        self.assertIsNone(response.data[0]["fit_score"])
        rfp_response = self.client.get(f"/api/rfps/{rfp.id}/")
        self.assertEqual(rfp_response.data["scoring_state"], "library_empty")

    def test_ready_library_with_null_scores_is_reported_as_scoring_failed(self):
        rfp = Rfp.objects.create(
            owner=self.user,
            workspace=self.workspace,
            title="Unscored with evidence",
            file="rfps/unscored.txt",
            status="ready",
        )
        requirement = Requirement.objects.create(
            rfp=rfp,
            workspace=self.workspace,
            order=0,
            text=self.QUERIES[0][0],
            category="Technical",
        )

        rfp_response = self.client.get(f"/api/rfps/{rfp.id}/")
        response = self.client.get(f"/api/rfps/{rfp.id}/requirements/")

        self.assertEqual(rfp_response.data["scoring_state"], "failed")
        self.assertEqual(response.data[0]["fit_state"], "scoring_failed")
        self.assertIsNone(requirement.fit_score)

    def test_embedding_failure_preserves_scores_and_exposes_a_retry_state(self):
        rfp = Rfp.objects.create(
            owner=self.user,
            workspace=self.workspace,
            title="Scoring failure RFP",
            file="rfps/failure.txt",
            status="ready",
        )
        requirement = Requirement.objects.create(
            rfp=rfp,
            workspace=self.workspace,
            order=0,
            text=self.QUERIES[0][0],
            category="Technical",
            fit_score=81,
            fit_reason="Previous verified score",
            matched_sources=[{"doc": "Previous source", "snippet": "Previous evidence"}],
            compliance_status="compliant",
            notes="Keep these notes.",
        )

        with patch("tenders.services.rag.embed", side_effect=RuntimeError("embedding unavailable")):
            rescore_rfp(rfp.id)

        requirement.refresh_from_db()
        rfp.refresh_from_db()
        self.assertEqual(requirement.fit_score, 81)
        self.assertEqual(requirement.fit_reason, "Previous verified score")
        self.assertEqual(requirement.matched_sources[0]["doc"], "Previous source")
        self.assertEqual(requirement.compliance_status, "compliant")
        self.assertEqual(requirement.notes, "Keep these notes.")
        self.assertEqual(rfp.status, "ready")
        rfp_response = self.client.get(f"/api/rfps/{rfp.id}/")
        self.assertEqual(rfp_response.data["scoring_state"], "failed")
        response = self.client.get(f"/api/rfps/{rfp.id}/requirements/")
        self.assertEqual(response.data[0]["fit_state"], "scoring_failed")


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

    def test_submission_rules_keep_compliance_notes_but_do_not_affect_fit_stats(self):
        Requirement.objects.filter(rfp=self.rfp_a).update(fit_score=50)
        page_rule = Requirement.objects.create(
            rfp=self.rfp_a,
            workspace=self.workspace_a,
            order=1,
            text="Responses must not exceed 20 pages.",
            category="Submission rules",
            fit_score=0,
        )
        price_rule = Requirement.objects.create(
            rfp=self.rfp_a,
            workspace=self.workspace_a,
            order=2,
            text="Pricing must be in AUD excluding GST.",
            category="Submission rules",
            fit_score=0,
        )

        response = self.client_a.get("/api/dashboard/")
        detail = self.client_a.get(f"/api/rfps/{self.rfp_a.id}/")
        updated = self.client_a.patch(
            f"/api/requirements/{page_rule.id}/",
            {"compliance_status": "compliant", "notes": "Confirmed against bid instructions."},
            format="json",
        )
        price_updated = self.client_a.patch(
            f"/api/requirements/{price_rule.id}/",
            {"compliance_status": "partial", "notes": "Confirm price basis."},
            format="json",
        )

        self.assertEqual(response.data["requirements"]["total"], 3)
        self.assertEqual(response.data["requirements"]["avg_fit"], 50)
        self.assertEqual(response.data["requirements"]["gaps"], 0)
        self.assertEqual(detail.data["avg_fit"], 50)
        self.assertEqual(updated.status_code, 200)
        page_rule.refresh_from_db()
        self.assertEqual(page_rule.compliance_status, "compliant")
        self.assertEqual(page_rule.notes, "Confirmed against bid instructions.")
        self.assertEqual(price_updated.status_code, 200)
        price_rule.refresh_from_db()
        self.assertEqual(price_rule.compliance_status, "partial")
        self.assertEqual(price_rule.notes, "Confirm price basis.")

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
