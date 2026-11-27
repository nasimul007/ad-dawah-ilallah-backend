from django.contrib import admin

from .models import (
    Announcement, AnnouncementRead, CourseReview, DueReminder, LessonAnswer, LessonQuestion,
    Notification, NotificationPreference,
)


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("id", "recipient", "kind", "title", "read_at", "emailed_at", "created_at")
    list_filter = ("kind",)
    search_fields = ("title", "recipient__username")
    raw_id_fields = ("recipient",)


@admin.register(NotificationPreference)
class NotificationPreferenceAdmin(admin.ModelAdmin):
    list_display = ("user", "email_enabled", "updated_at")
    raw_id_fields = ("user",)


@admin.register(Announcement)
class AnnouncementAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "institution", "course_offering", "pinned", "publish_at", "notified_at")
    list_filter = ("pinned", "institution")
    search_fields = ("title",)
    raw_id_fields = ("author", "course_offering")


admin.site.register(AnnouncementRead)


@admin.register(LessonQuestion)
class LessonQuestionAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "content", "author", "is_hidden", "created_at")
    list_filter = ("is_hidden",)
    raw_id_fields = ("author", "content", "accepted_answer")


@admin.register(LessonAnswer)
class LessonAnswerAdmin(admin.ModelAdmin):
    list_display = ("id", "question", "author", "author_is_staff", "is_hidden", "created_at")
    raw_id_fields = ("author", "question")


@admin.register(CourseReview)
class CourseReviewAdmin(admin.ModelAdmin):
    list_display = ("id", "course", "student", "rating", "is_hidden", "created_at")
    list_filter = ("rating", "is_hidden")
    raw_id_fields = ("student", "course")


@admin.register(DueReminder)
class DueReminderAdmin(admin.ModelAdmin):
    list_display = ("user", "kind", "object_id", "sent_at")
