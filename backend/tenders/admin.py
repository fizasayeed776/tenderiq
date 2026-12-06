from django.contrib import admin

from . import models

for m in (models.Rfp, models.Requirement, models.CapabilityDoc, models.Proposal, models.ProposalSection, models.Notification):
    admin.site.register(m)
