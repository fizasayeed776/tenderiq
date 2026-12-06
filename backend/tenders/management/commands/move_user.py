from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from tenders.models import Workspace, WorkspaceMembership, get_or_create_empty_owned_workspace


class Command(BaseCommand):
    help = "Move a user to a new workspace or an existing workspace."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--new-workspace", dest="new_workspace")
        parser.add_argument("--workspace", dest="existing_workspace")

    @transaction.atomic
    def handle(self, *args, **options):
        if options["new_workspace"] and options["existing_workspace"]:
            raise CommandError("Choose either --new-workspace or --workspace, not both.")
        User = get_user_model()
        try:
            user = User.objects.get(username=options["username"])
            membership = WorkspaceMembership.objects.select_related("workspace").get(user=user)
        except User.DoesNotExist as exc:
            raise CommandError(f"User {options['username']!r} does not exist.") from exc
        except WorkspaceMembership.DoesNotExist as exc:
            raise CommandError("This user does not have a workspace membership.") from exc

        if options["existing_workspace"]:
            matches = Workspace.objects.filter(name__iexact=options["existing_workspace"])
            if matches.count() != 1:
                raise CommandError(
                    f"Expected exactly one workspace named {options['existing_workspace']!r}; found {matches.count()}."
                )
            workspace = matches.first()
        elif options["new_workspace"]:
            workspace = Workspace.objects.create(name=options["new_workspace"], owner=user)
        else:
            workspace = get_or_create_empty_owned_workspace(user)

        membership.workspace = workspace
        membership.save(update_fields=["workspace"])
        self.stdout.write(self.style.SUCCESS(f"Moved {user.username} to {workspace.name}."))
