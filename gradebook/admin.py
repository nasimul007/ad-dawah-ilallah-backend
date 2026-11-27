from django.contrib import admin

from .models import LeaderboardPreference, RevisionRequest


@admin.register(LeaderboardPreference)
class LeaderboardPreferenceAdmin(admin.ModelAdmin):
    list_display = ("user", "show_name", "updated_at")
    list_filter = ("show_name",)
    search_fields = ("user__username", "user__full_name")


@admin.register(RevisionRequest)
class RevisionRequestAdmin(admin.ModelAdmin):
    list_display = ("submission", "requested_by", "requested_at", "resubmitted_at")
    raw_id_fields = ("submission", "requested_by")
