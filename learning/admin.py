from django.contrib import admin

from .models import Bookmark, Certificate, LearningActivity, LessonNote, LessonProgress


@admin.register(LessonProgress)
class LessonProgressAdmin(admin.ModelAdmin):
    list_display = ("user", "content", "status", "progress_percent", "time_spent_seconds", "updated_at")
    list_filter = ("status",)
    search_fields = ("user__username", "user__full_name", "content__title")
    raw_id_fields = ("user", "content")


@admin.register(LearningActivity)
class LearningActivityAdmin(admin.ModelAdmin):
    list_display = ("user", "date", "seconds", "lessons_completed")
    raw_id_fields = ("user",)


@admin.register(LessonNote)
class LessonNoteAdmin(admin.ModelAdmin):
    list_display = ("user", "content", "video_seconds", "created_at")
    raw_id_fields = ("user", "content")


@admin.register(Bookmark)
class BookmarkAdmin(admin.ModelAdmin):
    list_display = ("user", "content", "created_at")
    raw_id_fields = ("user", "content")


@admin.register(Certificate)
class CertificateAdmin(admin.ModelAdmin):
    list_display = ("code", "student_name", "course_title", "issue_date", "is_revoked")
    list_filter = ("is_revoked",)
    search_fields = ("code", "student_name", "course_title")
    raw_id_fields = ("enrollment", "student", "issued_by", "revoked_by")
    readonly_fields = ("code",)
