from django.contrib import admin

from .models import Exam, ExamAnswer, ExamAttempt, ExamSection, Question, QuestionBank, QuestionOption


class QuestionOptionInline(admin.TabularInline):
    model = QuestionOption
    extra = 0


@admin.register(Exam)
class ExamAdmin(admin.ModelAdmin):
    list_display = ("title", "course_offering", "status", "opens_at", "closes_at", "total_marks", "results_published")
    list_filter = ("status", "results_visibility", "institution")
    search_fields = ("title",)
    raw_id_fields = ("course_offering", "created_by")


@admin.register(Question)
class QuestionAdmin(admin.ModelAdmin):
    list_display = ("__str__", "type", "exam", "bank", "marks", "order")
    list_filter = ("type",)
    search_fields = ("prompt",)
    raw_id_fields = ("exam", "section", "bank")
    inlines = [QuestionOptionInline]


@admin.register(QuestionBank)
class QuestionBankAdmin(admin.ModelAdmin):
    list_display = ("name", "institution", "course")
    search_fields = ("name",)


@admin.register(ExamSection)
class ExamSectionAdmin(admin.ModelAdmin):
    list_display = ("title", "exam", "order")
    raw_id_fields = ("exam",)


@admin.register(ExamAttempt)
class ExamAttemptAdmin(admin.ModelAdmin):
    list_display = ("exam", "student", "attempt_number", "status", "score", "max_score", "needs_review")
    list_filter = ("status", "needs_review")
    raw_id_fields = ("exam", "student", "enrollment", "graded_by")


@admin.register(ExamAnswer)
class ExamAnswerAdmin(admin.ModelAdmin):
    list_display = ("attempt", "question", "marks_awarded", "is_correct", "needs_review")
    raw_id_fields = ("attempt", "question")
