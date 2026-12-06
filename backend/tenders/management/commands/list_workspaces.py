from django.core.management.base import BaseCommand
from django.db.models import Count

from tenders.models import Workspace


class Command(BaseCommand):
    help = "List workspaces, owners, members, and RFP/library counts without modifying data."

    def handle(self, *args, **options):
        workspaces = (
            Workspace.objects.select_related("owner")
            .prefetch_related("memberships__user")
            .annotate(
                rfp_count=Count("rfps", distinct=True),
                library_doc_count=Count("library_docs", distinct=True),
            )
            .order_by("id")
        )
        self.stdout.write("ID | Workspace | Owner | Owner is member | Members | RFPs | Library documents")
        for workspace in workspaces:
            memberships = list(workspace.memberships.all())
            member_usernames = ", ".join(
                membership.user.username for membership in memberships
            ) or "(none)"
            owner_is_member = any(
                membership.user_id == workspace.owner_id for membership in memberships
            )
            name = workspace.name.replace("\t", " ").replace("\r", " ").replace("\n", " ")
            self.stdout.write(
                f"{workspace.id} | {name} | {workspace.owner.username} | "
                f"{'yes' if owner_is_member else 'NO'} | {member_usernames} | "
                f"{workspace.rfp_count} | {workspace.library_doc_count}"
            )
