import secrets

import django.db.models.deletion
import tenders.models
from django.conf import settings
from django.db import migrations, models


def backfill_workspace(apps, schema_editor):
    Workspace = apps.get_model("tenders", "Workspace")
    WorkspaceMembership = apps.get_model("tenders", "WorkspaceMembership")
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    Rfp = apps.get_model("tenders", "Rfp")
    Requirement = apps.get_model("tenders", "Requirement")
    CapabilityDoc = apps.get_model("tenders", "CapabilityDoc")
    Chunk = apps.get_model("tenders", "Chunk")
    Proposal = apps.get_model("tenders", "Proposal")
    ProposalSection = apps.get_model("tenders", "ProposalSection")
    Notification = apps.get_model("tenders", "Notification")

    workspace = Workspace.objects.create(
        name="Default workspace",
        invite_code=secrets.token_urlsafe(32),
    )
    WorkspaceMembership.objects.bulk_create(
        [WorkspaceMembership(user_id=user_id, workspace_id=workspace.pk) for user_id in User.objects.values_list("id", flat=True)]
    )
    Rfp.objects.all().update(workspace_id=workspace.pk)
    Requirement.objects.all().update(workspace_id=workspace.pk)
    CapabilityDoc.objects.all().update(workspace_id=workspace.pk)
    Chunk.objects.all().update(workspace_id=workspace.pk)
    Proposal.objects.all().update(workspace_id=workspace.pk)
    ProposalSection.objects.all().update(workspace_id=workspace.pk)
    Notification.objects.all().update(workspace_id=workspace.pk)


class Migration(migrations.Migration):

    dependencies = [
        ("tenders", "0004_capabilitydoc_looks_like_rfp"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Workspace",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=255)),
                ("invite_code", models.CharField(default=tenders.models.generate_invite_code, max_length=64, unique=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={"ordering": ["name", "id"]},
        ),
        migrations.CreateModel(
            name="WorkspaceMembership",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("user", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="workspace_membership", to=settings.AUTH_USER_MODEL)),
                ("workspace", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="memberships", to="tenders.workspace")),
            ],
        ),
        migrations.AddField(
            model_name="rfp",
            name="workspace",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name="rfps", to="tenders.workspace"),
        ),
        migrations.AddField(
            model_name="requirement",
            name="workspace",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name="requirements", to="tenders.workspace"),
        ),
        migrations.AddField(
            model_name="capabilitydoc",
            name="workspace",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name="library_docs", to="tenders.workspace"),
        ),
        migrations.AddField(
            model_name="chunk",
            name="workspace",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name="chunks", to="tenders.workspace"),
        ),
        migrations.AddField(
            model_name="proposal",
            name="workspace",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name="proposals", to="tenders.workspace"),
        ),
        migrations.AddField(
            model_name="proposalsection",
            name="workspace",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name="proposal_sections", to="tenders.workspace"),
        ),
        migrations.AddField(
            model_name="notification",
            name="workspace",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name="notifications", to="tenders.workspace"),
        ),
        migrations.RunPython(backfill_workspace, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="rfp",
            name="workspace",
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="rfps", to="tenders.workspace"),
        ),
        migrations.AlterField(
            model_name="requirement",
            name="workspace",
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="requirements", to="tenders.workspace"),
        ),
        migrations.AlterField(
            model_name="capabilitydoc",
            name="workspace",
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="library_docs", to="tenders.workspace"),
        ),
        migrations.AlterField(
            model_name="chunk",
            name="workspace",
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="chunks", to="tenders.workspace"),
        ),
        migrations.AlterField(
            model_name="proposal",
            name="workspace",
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="proposals", to="tenders.workspace"),
        ),
        migrations.AlterField(
            model_name="proposalsection",
            name="workspace",
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="proposal_sections", to="tenders.workspace"),
        ),
        migrations.AlterField(
            model_name="notification",
            name="workspace",
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="notifications", to="tenders.workspace"),
        ),
        migrations.AlterField(
            model_name="rfp",
            name="file",
            field=models.FileField(upload_to=tenders.models.rfp_upload_path),
        ),
        migrations.AlterField(
            model_name="capabilitydoc",
            name="file",
            field=models.FileField(upload_to=tenders.models.library_upload_path),
        ),
    ]
