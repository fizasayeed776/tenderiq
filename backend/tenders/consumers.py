from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.utils import timezone

from .models import Proposal, ProposalSection, WorkspaceMembership


def workspace_user_group_name(workspace_id, user_id):
    return f"workspace_{workspace_id}_user_{user_id}"


def display_name(user):
    return user.get_full_name() or user.first_name or user.username


class ProposalConsumer(AsyncJsonWebsocketConsumer):
    """Live proposal room: presence, typing hints and real-time section edits."""

    async def connect(self):
        user = self.scope["user"]
        if not user.is_authenticated:
            await self.close(code=4401)
            return
        self.pid = int(self.scope["url_route"]["kwargs"]["proposal_id"])
        if not await self._exists():
            await self.close(code=4404)
            return
        self.workspace_id = await self._workspace_id()
        if self.workspace_id is None:
            await self.close(code=4404)
            return
        self.group = f"proposal_{self.pid}"
        self.user_group = workspace_user_group_name(self.workspace_id, user.id)
        self.me = {"id": user.id, "name": display_name(user)}
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.channel_layer.group_add(self.user_group, self.channel_name)
        await self.accept()
        await self.channel_layer.group_send(
            self.group, {"type": "user.hello", "user": self.me, "sender": self.channel_name}
        )

    async def disconnect(self, code):
        if hasattr(self, "group"):
            await self.channel_layer.group_send(
                self.group, {"type": "user.bye", "user": self.me, "sender": self.channel_name}
            )
            await self.channel_layer.group_discard(self.group, self.channel_name)
            await self.channel_layer.group_discard(self.user_group, self.channel_name)

    # ---- messages from this browser ----
    async def receive_json(self, content, **kwargs):
        if not await self._is_member():
            await self.close(code=4403)
            return
        kind = content.get("type")
        if kind == "edit":
            try:
                section_id = int(content.get("section_id"))
            except (TypeError, ValueError):
                return
            text = str(content.get("content", ""))[:60000]
            if await self._save(section_id, text):
                await self.send_json({"type": "saved", "section_id": section_id})
                await self.channel_layer.group_send(
                    self.group,
                    {
                        "type": "section.update",
                        "section_id": section_id,
                        "content": text,
                        "user": self.me,
                        "sender": self.channel_name,
                    },
                )
        elif kind == "typing":
            await self.channel_layer.group_send(
                self.group,
                {
                    "type": "user.typing",
                    "section_id": content.get("section_id"),
                    "user": self.me,
                    "sender": self.channel_name,
                },
            )

    # ---- events from the group ----
    async def user_hello(self, event):
        if event["sender"] == self.channel_name:
            return
        await self.send_json({"type": "join", "user": event["user"]})
        await self.channel_layer.send(event["sender"], {"type": "user.here", "user": self.me})

    async def user_here(self, event):
        await self.send_json({"type": "join", "user": event["user"]})

    async def user_bye(self, event):
        if event["sender"] != self.channel_name and event["user"]["id"] != self.me["id"]:
            await self.send_json({"type": "leave", "user": event["user"]})

    async def user_typing(self, event):
        if event["sender"] != self.channel_name:
            await self.send_json(
                {"type": "typing", "section_id": event["section_id"], "user": event["user"]}
            )

    async def section_update(self, event):
        if event["sender"] != self.channel_name:
            await self.send_json(
                {
                    "type": "section",
                    "section_id": event["section_id"],
                    "content": event["content"],
                    "user": event["user"],
                }
            )

    async def workspace_user_removed(self, event):
        await self.close(code=4403)

    # ---- db helpers ----
    @database_sync_to_async
    def _exists(self):
        user = self.scope["user"]
        return Proposal.objects.filter(
            id=self.pid,
            workspace__memberships__user_id=user.id,
        ).exists()

    @database_sync_to_async
    def _workspace_id(self):
        return Proposal.objects.filter(
            id=self.pid,
            workspace__memberships__user_id=self.scope["user"].id,
        ).values_list("workspace_id", flat=True).first()

    @database_sync_to_async
    def _save(self, section_id, text):
        from django.db import transaction

        with transaction.atomic():
            if not WorkspaceMembership.objects.select_for_update().filter(
                user_id=self.me["id"], workspace_id=self.workspace_id
            ).exists():
                return False
            return (
                ProposalSection.objects.filter(
                    id=section_id, proposal_id=self.pid, workspace_id=self.workspace_id
                ).update(
                    content=text, updated_at=timezone.now(), last_editor_id=self.me["id"], is_ai_draft=False
                )
                > 0
            )

    @database_sync_to_async
    def _is_member(self):
        return (
            WorkspaceMembership.objects.filter(
                user_id=self.me["id"], workspace_id=self.workspace_id
            ).exists()
        )
