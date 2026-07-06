from django.db import models


class PublicCourse(models.Model):
    """
    A simple, standalone course model for the public-facing landing page.
    Independent of the complex academic Course model — no institution, 
    credit hours, or enrollment required. Admins create these directly.
    Images are stored as Cloudflare R2 URLs via the presigned-upload flow.
    """
    LEVEL_CHOICES = [
        ('beginner', 'Beginner'),
        ('intermediate', 'Intermediate'),
        ('advanced', 'Advanced'),
        ('all', 'All Levels'),
    ]

    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, null=True)
    thumbnail_url = models.CharField(
        max_length=1000, blank=True, null=True,
        help_text="Public image URL (Cloudflare R2)"
    )
    category = models.CharField(max_length=100, blank=True, null=True)
    level = models.CharField(
        max_length=20, choices=LEVEL_CHOICES,
        default='all', blank=True
    )
    duration = models.CharField(
        max_length=100, blank=True, null=True,
        help_text="Human-readable duration, e.g. '12 Weeks'"
    )
    syllabus = models.TextField(blank=True, null=True)
    is_published = models.BooleanField(default=False)
    order = models.IntegerField(
        default=0,
        help_text="Display order on the landing page (lower = first)"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'public_courses'
        ordering = ['order', 'title']

    def __str__(self):
        return self.title
