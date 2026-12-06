from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from tenders.models import (
    CapabilityDoc,
    Notification,
    Proposal,
    Rfp,
    Workspace,
    WorkspaceMembership,
)


class Command(BaseCommand):
    help = "Safely preview or remove test users and their empty owned workspaces."

    def add_arguments(self, parser):
        parser.add_argument("--usernames", required=True, help="Comma-separated usernames.")
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Remove eligible users. Without this flag the command is a dry run.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Allow removal when the affected workspaces contain RFPs or library documents.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        usernames = [part.strip() for part in options["usernames"].split(",")]
        if not usernames or any(not username for username in usernames):
            raise CommandError("Provide one or more comma-separated usernames.")
        if len(set(usernames)) != len(usernames):
            raise CommandError("Each username may be listed only once.")

        User = get_user_model()
        targets = [
            self._inspect_target(User, username, options["force"])
            for username in usernames
        ]

        if not options["confirm"]:
            self.stdout.write(self.style.WARNING("DRY RUN — no users or workspaces will be removed."))
        for target in targets:
            self._write_report(target)

        blocked = [target for target in targets if target["blockers"]]
        if not options["confirm"]:
            return
        if blocked:
            raise CommandError(
                "No users were removed because one or more targets failed the safety checks."
            )

        for target in targets:
            user = target["user"]
            workspace_ids = target["workspace_ids_to_delete"]
            workspace_names = target["workspace_names_to_delete"]

            WorkspaceMembership.objects.filter(
                user=user, workspace_id__in=workspace_ids
            ).delete()
            Workspace.objects.filter(id__in=workspace_ids).delete()
            user.delete()

            workspace_summary = ", ".join(workspace_names) if workspace_names else "(none)"
            counts = target["counts"]
            self.stdout.write(
                self.style.SUCCESS(
                    f"Removed {target['username']}; workspaces: {workspace_summary}; "
                    f"RFPs: {counts['rfps']}, library documents: {counts['library_docs']}, "
                    f"proposals: {counts['proposals']}, notifications: {counts['notifications']}."
                )
            )

    def _inspect_target(self, User, username, force):
        user = User.objects.select_for_update().filter(username=username).first()
        target = {
            "username": username,
            "user": user,
            "workspace": None,
            "only_member": None,
            "workspace_ids_to_delete": [],
            "workspace_names_to_delete": [],
            "counts": {"rfps": 0, "library_docs": 0, "proposals": 0, "notifications": 0},
            "blockers": [],
        }
        if user is None:
            target["blockers"].append("user does not exist")
            return target

        if user.is_superuser:
            target["blockers"].append("superusers cannot be removed")

        membership = (
            WorkspaceMembership.objects.select_for_update()
            .select_related("workspace")
            .filter(user=user)
            .first()
        )
        if membership is None:
            target["blockers"].append("user has no workspace membership")
        else:
            target["workspace"] = membership.workspace
            other_members = WorkspaceMembership.objects.filter(
                workspace_id=membership.workspace_id
            ).exclude(user_id=user.id).count()
            target["only_member"] = other_members == 0
            if other_members:
                target["blockers"].append(
                    f"workspace has {other_members} other member(s)"
                )

        owned_workspaces = list(
            Workspace.objects.select_for_update().filter(owner_id=user.id).order_by("id")
        )
        for workspace in owned_workspaces:
            other_members = WorkspaceMembership.objects.filter(
                workspace_id=workspace.id
            ).exclude(user_id=user.id).count()
            if other_members:
                target["blockers"].append(
                    f"owned workspace {workspace.name!r} has {other_members} other member(s)"
                )
            else:
                target["workspace_ids_to_delete"].append(workspace.id)
                target["workspace_names_to_delete"].append(workspace.name)

        deleting_workspace_ids = target["workspace_ids_to_delete"]
        populated_rfps = Rfp.objects.filter(workspace_id__in=deleting_workspace_ids).count()
        populated_docs = CapabilityDoc.objects.filter(
            workspace_id__in=deleting_workspace_ids
        ).count()
        if not force and (populated_rfps or populated_docs):
            target["blockers"].append(
                "workspace data to be deleted requires --force "
                f"({populated_rfps} RFP(s), {populated_docs} library document(s))"
            )

        target["counts"]["rfps"] = Rfp.objects.filter(
            workspace_id__in=deleting_workspace_ids
        ).count()
        target["counts"]["library_docs"] = CapabilityDoc.objects.filter(
            workspace_id__in=deleting_workspace_ids
        ).count()
        target["counts"]["proposals"] = Proposal.objects.filter(
            workspace_id__in=deleting_workspace_ids
        ).count()
        target["counts"]["notifications"] = Notification.objects.filter(
            Q(workspace_id__in=deleting_workspace_ids) | Q(user_id=user.id)
        ).distinct().count()
        target["kept_uploads"] = {
            "rfps": Rfp.objects.filter(owner_id=user.id)
            .exclude(workspace_id__in=deleting_workspace_ids)
            .count(),
            "library_docs": CapabilityDoc.objects.filter(uploaded_by_id=user.id)
            .exclude(workspace_id__in=deleting_workspace_ids)
            .count(),
        }
        return target

    def _write_report(self, target):
        self.stdout.write(f"User: {target['username']}")
        workspace = target["workspace"]
        if workspace is None:
            self.stdout.write("  Workspace: (no membership)")
            self.stdout.write("  Only member: unknown")
        else:
            self.stdout.write(f"  Workspace: {workspace.name} (ID {workspace.id})")
            self.stdout.write(
                f"  Only member: {'yes' if target['only_member'] else 'no'}"
            )

        counts = target["counts"]
        self.stdout.write(
            "  Would remove: "
            f"{counts['rfps']} RFP(s), {counts['library_docs']} library document(s), "
            f"{counts['proposals']} proposal(s), {counts['notifications']} notification(s)"
        )
        kept_uploads = target.get("kept_uploads", {"rfps": 0, "library_docs": 0})
        self.stdout.write(
            "  Kept in other workspaces: "
            f"{kept_uploads['rfps']} RFP(s) and {kept_uploads['library_docs']} "
            "library document(s) uploaded by this user (uploader becomes former member)"
        )
        if target["blockers"]:
            self.stdout.write(self.style.ERROR("  Refused: " + "; ".join(target["blockers"])))
        else:
            self.stdout.write(self.style.SUCCESS("  Eligible for removal"))
