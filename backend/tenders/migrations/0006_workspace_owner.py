import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def assign_workspace_owners(apps, schema_editor):
    Workspace = apps.get_model("tenders", "Workspace")
    WorkspaceMembership = apps.get_model("tenders", "WorkspaceMembership")
    Rfp = apps.get_model("tenders", "Rfp")
    Requirement = apps.get_model("tenders", "Requirement")
    CapabilityDoc = apps.get_model("tenders", "CapabilityDoc")
    Chunk = apps.get_model("tenders", "Chunk")
    Proposal = apps.get_model("tenders", "Proposal")
    ProposalSection = apps.get_model("tenders", "ProposalSection")
    Notification = apps.get_model("tenders", "Notification")

    related_models = (
        Rfp, Requirement, CapabilityDoc, Chunk, Proposal, ProposalSection, Notification,
    )
    for workspace in Workspace.objects.all().iterator():
        owner_id = (
            WorkspaceMembership.objects.filter(workspace_id=workspace.pk)
            .order_by("user__date_joined", "user_id")
            .values_list("user_id", flat=True)
            .first()
        )
        if owner_id is not None:
            Workspace.objects.filter(pk=workspace.pk).update(owner_id=owner_id)
        elif any(model.objects.filter(workspace_id=workspace.pk).exists() for model in related_models):
            raise RuntimeError(
                f"Workspace {workspace.pk} has data but no members; assign an owner before migrating."
            )
        else:
            workspace.delete()


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ("tenders", "0005_workspace_tenancy"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="workspace",
            name="owner",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="owned_workspace",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.RunPython(assign_workspace_owners, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="workspace",
            name="owner",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="owned_workspace",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
    ]
